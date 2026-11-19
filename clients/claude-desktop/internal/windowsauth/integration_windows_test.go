//go:build windows

package windowsauth

import (
	"context"
	"crypto/x509"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"os/user"
	"strings"
	"sync"
	"testing"
)

// Run against NegotiateLab --mode token with the development CA installed.
// Use the configured Windows agent to verify issuance of a real native
// authentication token.
func TestNativeTokenIntegration(t *testing.T) {
	if os.Getenv("ROKORAG_WINDOWS_AUTH_LAB") != "1" {
		t.Skip("requires running Native token lab and trusted certificate")
	}
	source := NewSource(func(ctx context.Context) (Token, error) {
		return Exchange(ctx, "https://localhost:17443/auth/windows/token", "https://localhost:17444/mcp", "")
	})
	token, err := source.Token(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	request, _ := http.NewRequest("POST", "https://localhost:17444/mcp", strings.NewReader(`{}`))
	request.Header.Set("Authorization", "Bearer "+token)
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	body, _ := io.ReadAll(response.Body)
	if response.StatusCode != 200 {
		t.Fatalf("MCP fixture HTTP %d", response.StatusCode)
	}
	var result struct {
		SID       string
		Decisions []string
	}
	if err := json.Unmarshal(body, &result); err != nil {
		t.Fatal(err)
	}
	if result.SID == "" || len(result.Decisions) != 2 || result.Decisions[0] != "Allow" || result.Decisions[1] != "Deny" {
		t.Fatalf("wrong ACL decisions: %s", body)
	}
	if _, err := Exchange(context.Background(), "https://localhost:17443/auth/windows/token", "https://wrong.example/mcp", ""); err == nil {
		t.Fatal("wrong resource accepted")
	}
	for _, missing := range []bool{false, true} {
		_, err := exchangeBound(context.Background(), "https://localhost:17443/auth/windows/token", "https://localhost:17444/mcp", "", func(cert *x509.Certificate) ([]byte, error) {
			if missing {
				return nil, nil
			}
			binding, err := endpointBinding(cert)
			binding[len(binding)-1] ^= 0xff
			return binding, err
		})
		if err == nil {
			t.Fatalf("invalid channel binding accepted (missing=%v)", missing)
		}
	}
	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := Exchange(context.Background(), "https://localhost:17443/auth/windows/token", "https://localhost:17444/mcp", ""); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
}

// Exercise the MCP request path with the configured native Windows authentication
// endpoint.
func TestMCPWindowsIntegration(t *testing.T) {
	if os.Getenv("ROKORAG_WINDOWS_AUTH_LAB") != "1" {
		t.Skip("requires Native token lab")
	}
	resource := "https://localhost:17444/mcp"
	source := NewSource(func(ctx context.Context) (Token, error) { return ExchangeMCP(ctx, resource) })
	token, err := source.Token(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	request, _ := http.NewRequest("POST", resource, strings.NewReader(`{}`))
	request.Header.Set("Authorization", "Bearer "+token)
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	var result struct {
		SID       string
		Decisions []string
	}
	if response.StatusCode != 200 || json.NewDecoder(response.Body).Decode(&result) != nil || result.SID == "" ||
		len(result.Decisions) != 2 || result.Decisions[0] != "Allow" || result.Decisions[1] != "Deny" {
		t.Fatal("wrong SID or file decisions")
	}
	current, err := user.Current()
	if err != nil || result.SID != current.Uid {
		t.Fatal("Native did not resolve the current Windows SID")
	}
	// The Windows local NTLM optimization can accept incorrect channel bindings.
	// The mandatory application proof must reject a valid signature for a different
	// resource, exchange, or nonce even in that same-machine case.
	for _, field := range []int{1, 2, 3, 4} {
		_, err := exchangeMCP(context.Background(), resource, func(message []byte) []byte {
			fields := strings.Split(string(message), "\n")
			fields[field] += "wrong"
			return []byte(strings.Join(fields, "\n"))
		})
		if err == nil {
			t.Fatalf("accepted modified proof field %d", field)
		}
	}
	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := ExchangeMCP(context.Background(), resource); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
}
