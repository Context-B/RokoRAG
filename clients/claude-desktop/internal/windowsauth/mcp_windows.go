//go:build windows

package windowsauth

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"syscall"
	"time"

	"github.com/alexbrainman/sspi"
	"github.com/alexbrainman/sspi/negotiate"
)

// ExchangeMCP carries Windows authentication through the existing MCP origin.
// HTTPS authenticates that origin; a mandatory SSPI signature binds issuance to
// its exact resource URL, the exchange ID, and Native's one-time nonce. The
// application binding intentionally does not pretend to be an end-to-end TLS CBT.
func ExchangeMCP(ctx context.Context, resource string) (Token, error) {
	return exchangeMCP(ctx, resource, nil)
}

// mutateProof is available only to package tests for negative controls.
func exchangeMCP(ctx context.Context, resource string, mutateProof func([]byte) []byte) (Token, error) {
	endpoint, err := MCPEndpoint(resource)
	if err != nil {
		return Token{}, err
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	transport := &http.Transport{TLSClientConfig: &tls.Config{MinVersion: tls.VersionTLS12}, MaxResponseHeaderBytes: 8192}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	session := ""
	type reply struct {
		Protocol int    `json:"protocol"`
		Target   string `json:"target"`
		Step     string `json:"step"`
		Session  string `json:"session"`
		Blob     string `json:"blob"`
		Nonce    string `json:"nonce"`
		Token
	}
	send := func(blob, proof string) (reply, error) {
		body, _ := json.Marshal(map[string]string{"resource": resource, "session": session, "blob": blob, "proof": proof})
		request, _ := http.NewRequestWithContext(ctx, "POST", endpoint, bytes.NewReader(body))
		request.Header.Set("Content-Type", "application/json")
		response, err := client.Do(request)
		if err != nil {
			return reply{}, err
		}
		defer response.Body.Close()
		data, err := io.ReadAll(io.LimitReader(response.Body, 32769))
		if err != nil {
			return reply{}, err
		}
		if response.StatusCode != 200 {
			return reply{}, fmt.Errorf("Windows authentication through MCP failed: HTTP %d", response.StatusCode)
		}
		var result reply
		if len(data) > 32768 || json.Unmarshal(data, &result) != nil {
			return reply{}, errors.New("invalid Windows exchange response")
		}
		return result, nil
	}
	first, err := send("", "")
	if err != nil {
		return Token{}, err
	}
	if first.Step != "continue" || len(first.Session) != 64 || first.Blob != "" {
		return Token{}, errors.New("invalid Windows exchange challenge")
	}
	if first.Protocol != 3 || ValidateNativeTarget(first.Target) != nil {
		return Token{}, errors.New("Native did not provide supported Windows identity discovery; update Native and the desktop bundle")
	}
	// This target comes only from Native through the trusted MCP HTTPS origin.
	// It is a Windows service identity, never an address to dial.
	target, err := syscall.UTF16PtrFromString(first.Target)
	if err != nil {
		return Token{}, err
	}
	session = first.Session
	credentials, err := negotiate.AcquireCurrentUserCredentials()
	if err != nil {
		return Token{}, fmt.Errorf("Windows credentials unavailable: %w", err)
	}
	defer credentials.Release()
	security := sspi.NewClientContext(credentials, sspi.ISC_REQ_CONNECTION|sspi.ISC_REQ_INTEGRITY)
	defer func() {
		if security.Handle != nil {
			security.Release()
		}
	}()
	info, err := negotiate.GetPackageInfo()
	if err != nil {
		return Token{}, err
	}
	application := []byte("RokoRAG Windows MCP v3\n" + resource + "\n" + first.Target)
	binding := make([]byte, 32+len(application))
	binary.LittleEndian.PutUint32(binding[24:], uint32(len(application)))
	binary.LittleEndian.PutUint32(binding[28:], 32)
	copy(binding[32:], application)
	update := func(incoming []byte) (bool, []byte, error) {
		var input [2]sspi.SecBuffer
		input[0].Set(sspi.SECBUFFER_TOKEN, incoming)
		input[1].Set(sspi.SECBUFFER_CHANNEL_BINDINGS, binding)
		var output [1]sspi.SecBuffer
		output[0].Set(sspi.SECBUFFER_TOKEN, make([]byte, info.MaxToken))
		descriptor := sspi.NewSecBufferDesc(output[:])
		status := security.Update(target, descriptor, sspi.NewSecBufferDesc(input[:]))
		switch status {
		case sspi.SEC_E_OK:
			return true, output[0].Bytes(), nil
		case sspi.SEC_I_CONTINUE_NEEDED:
			return false, output[0].Bytes(), nil
		case sspi.SEC_I_COMPLETE_NEEDED, sspi.SEC_I_COMPLETE_AND_CONTINUE:
			if result := sspi.CompleteAuthToken(security.Handle, descriptor); result != sspi.SEC_E_OK {
				return false, nil, result
			}
			return status == sspi.SEC_I_COMPLETE_NEEDED, output[0].Bytes(), nil
		default:
			return false, nil, fmt.Errorf("Windows Negotiate failed: %w", status)
		}
	}
	complete, outgoing, err := update(nil)
	if err != nil {
		return Token{}, err
	}
	for round := 0; round < 5; round++ {
		result, err := send(base64.StdEncoding.EncodeToString(outgoing), "")
		if err != nil {
			return Token{}, err
		}
		if result.Session != session {
			return Token{}, errors.New("Windows exchange session changed")
		}
		outgoing = nil
		if result.Blob != "" {
			incoming, err := base64.StdEncoding.DecodeString(result.Blob)
			if err != nil {
				return Token{}, errors.New("invalid Windows authentication blob")
			}
			complete, outgoing, err = update(incoming)
			if err != nil {
				return Token{}, err
			}
		}
		if result.Step == "proof" {
			if !complete || len(outgoing) != 0 || len(result.Nonce) != 64 {
				return Token{}, errors.New("invalid Windows proof challenge")
			}
			message := []byte("RokoRAG Windows MCP v3\n" + resource + "\n" + session + "\n" + result.Nonce + "\n" + first.Target)
			if mutateProof != nil {
				message = mutateProof(message)
			}
			_, size, _, _, err := security.Sizes()
			if err != nil {
				return Token{}, err
			}
			var buffers [2]sspi.SecBuffer
			buffers[0].Set(sspi.SECBUFFER_TOKEN, make([]byte, size))
			buffers[1].Set(sspi.SECBUFFER_DATA, message)
			if status := sspi.MakeSignature(security.Handle, 0, sspi.NewSecBufferDesc(buffers[:]), 0); status != sspi.SEC_E_OK {
				return Token{}, status
			}
			issued, err := send("", base64.StdEncoding.EncodeToString(buffers[0].Bytes()))
			if err != nil {
				return Token{}, err
			}
			return issued.Token, nil
		}
		if result.Step != "continue" || len(outgoing) == 0 {
			return Token{}, errors.New("Windows authentication did not continue")
		}
	}
	return Token{}, errors.New("Windows authentication exceeded handshake limit")
}
