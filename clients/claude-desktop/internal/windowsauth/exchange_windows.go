//go:build windows

package windowsauth

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/alexbrainman/sspi"
	"github.com/alexbrainman/sspi/negotiate"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"syscall"
	"time"
)

// Exchange uses one dedicated TLS connection for the entire SSPI handshake.
// It never follows redirects, uses proxy environment variables, or replays a
// handshake on a replacement connection. A fresh call creates fresh credentials.
func Exchange(ctx context.Context, endpoint, resource, spn string) (Token, error) {
	return exchangeBound(ctx, endpoint, resource, spn, endpointBinding)
}

// The binding function is injected only by package tests for negative controls.
func exchangeBound(ctx context.Context, endpoint, resource, spn string, bind func(*x509.Certificate) ([]byte, error)) (Token, error) {
	if err := ValidateEndpoint(endpoint); err != nil {
		return Token{}, err
	}
	u, _ := url.Parse(endpoint)
	if spn == "" {
		spn = "HTTP/" + u.Hostname()
	}
	target, err := syscall.UTF16PtrFromString(spn)
	if err != nil {
		return Token{}, err
	}
	port := u.Port()
	if port == "" {
		port = "443"
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	dialer := tls.Dialer{NetDialer: &net.Dialer{Timeout: 10 * time.Second}, Config: &tls.Config{MinVersion: tls.VersionTLS12, ServerName: u.Hostname(), NextProtos: []string{"http/1.1"}}}
	connection, err := dialer.DialContext(ctx, "tcp", net.JoinHostPort(u.Hostname(), port))
	if err != nil {
		return Token{}, fmt.Errorf("Windows authentication TLS connection failed: %w", err)
	}
	defer connection.Close()
	stop := context.AfterFunc(ctx, func() { connection.Close() })
	defer stop()
	deadline, _ := ctx.Deadline()
	connection.SetDeadline(deadline)
	peer := connection.(*tls.Conn).ConnectionState().PeerCertificates[0]
	binding, err := bind(peer)
	if err != nil {
		return Token{}, err
	}
	reader := bufio.NewReader(connection)
	body, _ := json.Marshal(map[string]string{"resource": resource})
	proof := ""
	exchange := func(token []byte) (*http.Response, []byte, error) {
		request, _ := http.NewRequestWithContext(ctx, "POST", endpoint, bytes.NewReader(body))
		request.Header.Set("Content-Type", "application/json")
		if proof != "" {
			request.Header.Set("X-RokoRAG-Windows-Proof", proof)
		}
		if len(token) > 0 {
			request.Header.Set("Authorization", "Negotiate "+base64.StdEncoding.EncodeToString(token))
		}
		if err := request.Write(connection); err != nil {
			return nil, nil, err
		}
		response, err := http.ReadResponse(reader, request)
		if err != nil {
			return nil, nil, err
		}
		data, err := io.ReadAll(io.LimitReader(response.Body, 16385))
		response.Body.Close()
		if len(data) > 16384 {
			return nil, nil, errors.New("Windows authentication response exceeded limit")
		}
		return response, data, err
	}
	response, _, err := exchange(nil)
	if err != nil {
		return Token{}, err
	}
	if response.StatusCode != 401 || !strings.EqualFold(response.Header.Get("WWW-Authenticate"), "Negotiate") {
		return Token{}, fmt.Errorf("Windows authentication expected a Negotiate challenge; HTTP %d", response.StatusCode)
	}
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
	update := func(incoming []byte) (bool, []byte, error) {
		output := make([]byte, info.MaxToken)
		var in [2]sspi.SecBuffer
		in[0].Set(sspi.SECBUFFER_TOKEN, incoming)
		in[1].Set(sspi.SECBUFFER_CHANNEL_BINDINGS, binding)
		var out [1]sspi.SecBuffer
		out[0].Set(sspi.SECBUFFER_TOKEN, output)
		descriptor := sspi.NewSecBufferDesc(out[:])
		status := security.Update(target, descriptor, sspi.NewSecBufferDesc(in[:]))
		switch status {
		case sspi.SEC_E_OK:
			return true, out[0].Bytes(), nil
		case sspi.SEC_I_CONTINUE_NEEDED:
			return false, out[0].Bytes(), nil
		case sspi.SEC_I_COMPLETE_NEEDED, sspi.SEC_I_COMPLETE_AND_CONTINUE:
			if result := sspi.CompleteAuthToken(security.Handle, descriptor); result != sspi.SEC_E_OK {
				return false, nil, result
			}
			return status == sspi.SEC_I_COMPLETE_NEEDED, out[0].Bytes(), nil
		default:
			return false, nil, fmt.Errorf("Windows Negotiate failed: %w", status)
		}
	}
	complete, outgoing, err := update(nil)
	if err != nil {
		return Token{}, err
	}
	for round := 0; round < 5; round++ {
		response, data, err := exchange(outgoing)
		if err != nil {
			return Token{}, err
		}
		challenge := response.Header.Get("WWW-Authenticate")
		outgoing = nil
		if strings.HasPrefix(strings.ToLower(challenge), "negotiate ") {
			incoming, err := base64.StdEncoding.DecodeString(challenge[10:])
			if err != nil {
				return Token{}, errors.New("invalid Native Negotiate challenge")
			}
			complete, outgoing, err = update(incoming)
			if err != nil {
				return Token{}, err
			}
		}
		if response.StatusCode == 202 {
			if !complete || len(outgoing) > 0 {
				return Token{}, errors.New("Native returned success before SSPI completed")
			}
			var challenge struct {
				Nonce string `json:"proof_nonce"`
			}
			if json.Unmarshal(data, &challenge) != nil || len(challenge.Nonce) != 64 {
				return Token{}, errors.New("invalid Native proof challenge")
			}
			message := []byte("RokoRAG Windows session v1\n" + resource + "\n" + challenge.Nonce + "\n" + base64.StdEncoding.EncodeToString(binding))
			_, size, _, _, err := security.Sizes()
			if err != nil {
				return Token{}, err
			}
			var buffers [2]sspi.SecBuffer
			buffers[0].Set(sspi.SECBUFFER_TOKEN, make([]byte, size))
			buffers[1].Set(sspi.SECBUFFER_DATA, message)
			if status := sspi.MakeSignature(security.Handle, 0, sspi.NewSecBufferDesc(buffers[:]), 0); status != sspi.SEC_E_OK {
				return Token{}, fmt.Errorf("Windows channel proof failed: %w", status)
			}
			proof = base64.StdEncoding.EncodeToString(buffers[0].Bytes())
			response, data, err = exchange(nil)
			if err != nil {
				return Token{}, err
			}
			if response.StatusCode != 200 {
				return Token{}, fmt.Errorf("Native rejected Windows channel proof: HTTP %d", response.StatusCode)
			}
			var token Token
			if err := json.Unmarshal(data, &token); err != nil {
				return Token{}, errors.New("invalid Native token response")
			}
			return token, nil
		}
		if response.StatusCode != 401 || len(outgoing) == 0 {
			return Token{}, fmt.Errorf("Windows authentication rejected: HTTP %d (check account, SPN, Windows policy and channel binding)", response.StatusCode)
		}
	}
	return Token{}, errors.New("Windows authentication exceeded handshake limit")
}
