package windowsauth

import (
	"context"
	"crypto/x509"
	"encoding/binary"
	"errors"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// Use an expiring cached token to check that callers share a renewal and that
// invalidation forces a later refresh.
func TestCoalescedRenewalExpiryAndInvalidation(t *testing.T) {
	var calls atomic.Int32
	now := time.Now()
	source := NewSource(func(context.Context) (Token, error) {
		calls.Add(1)
		return Token{"rrw1_" + strings.Repeat("A", 64), "Bearer", 300}, nil
	})
	source.now = func() time.Time { return now }
	var wg sync.WaitGroup
	for i := 0; i < 20; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := source.Token(context.Background()); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
	if calls.Load() != 1 {
		t.Fatal("concurrent callers did not share renewal")
	}
	now = now.Add(271 * time.Second)
	if _, err := source.Token(context.Background()); err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 2 {
		t.Fatal("token not renewed before expiry")
	}
	source.Invalidate()
	if _, err := source.Token(context.Background()); err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 3 {
		t.Fatal("revoked token reused")
	}
}
// Verify that a failed refresh cannot fall back to the token that required renewal.
func TestFailedRenewalDoesNotUseOldToken(t *testing.T) {
	now := time.Now()
	fail := false
	source := NewSource(func(context.Context) (Token, error) {
		if fail {
			return Token{}, errors.New("offline")
		}
		return Token{"rrw1_" + strings.Repeat("B", 64), "Bearer", 300}, nil
	})
	source.now = func() time.Time { return now }
	source.Token(context.Background())
	now = now.Add(301 * time.Second)
	fail = true
	if token, err := source.Token(context.Background()); err == nil || token != "" {
		t.Fatal("expired token used")
	}
}
// Check the binding bytes and certificate algorithm that must agree with the native
// authentication protocol.
func TestBindingLayoutAndCertificateAlgorithm(t *testing.T) {
	for _, algorithm := range []x509.SignatureAlgorithm{x509.SHA1WithRSA, x509.SHA256WithRSA, x509.SHA384WithRSA, x509.SHA512WithRSA} {
		binding, err := endpointBinding(&x509.Certificate{Raw: []byte("certificate"), SignatureAlgorithm: algorithm})
		if err != nil {
			t.Fatal(err)
		}
		if binary.LittleEndian.Uint32(binding[28:]) != 32 || int(binary.LittleEndian.Uint32(binding[24:])) != len(binding)-32 || !strings.HasPrefix(string(binding[32:]), "tls-server-end-point:") {
			t.Fatal("invalid SSPI binding layout")
		}
	}
	if _, err := endpointBinding(&x509.Certificate{SignatureAlgorithm: x509.UnknownSignatureAlgorithm}); err == nil {
		t.Fatal("unknown algorithm accepted")
	}
}
// Check that native authentication endpoint validation rejects addresses outside the
// permitted form.
func TestEndpointValidation(t *testing.T) {
	for _, endpoint := range []string{"http://host/auth/windows/token", "https://host/mcp", "https://user@host/auth/windows/token", "https://host/auth/windows/token?x=1"} {
		if ValidateEndpoint(endpoint) == nil {
			t.Fatal(endpoint)
		}
	}
}

// Verify that native authentication derives its destination from the resource
// origin.
func TestMCPAuthenticationUsesOnlyTheResourceOrigin(t *testing.T) {
	endpoint, err := MCPEndpoint("https://rag.example:8443/mcp")
	if err != nil || endpoint != "https://rag.example:8443/oauth/windows" {
		t.Fatal(endpoint, err)
	}
	for _, value := range []string{"http://host/mcp", "https://user@host/mcp", "https://host/mcp?x=1", "https://host/mcp#fragment", "https://host/other", "https://host/%6dcp"} {
		if _, err := MCPEndpoint(value); err == nil {
			t.Fatalf("accepted %q", value)
		}
	}
}

// Check the identity rules the Windows client applies before using the native
// service.
func TestNativeServiceIdentityValidation(t *testing.T) {
	for _, value := range []string{"HTTP/NATIVE-PC", "HTTP/native.example.test"} {
		if err := ValidateNativeTarget(value); err != nil {
			t.Fatal(err)
		}
	}
	for _, value := range []string{"", "HTTP/", "HTTP/host:443", "HTTP/user@host", "HTTP/host/path", "LDAP/host", "https://host", "HTTP/host\n", "HTTP/a..b", "HTTP/" + strings.Repeat("a", 64)} {
		if ValidateNativeTarget(value) == nil {
			t.Fatalf("accepted %q", value)
		}
	}
}
