package personalauth

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

type roundTrip func(*http.Request) (*http.Response, error)

func (f roundTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

// Reject a resource URL that cannot safely identify the protected MCP endpoint.
func TestRejectsUnsafeResource(t *testing.T) {
	for _, value := range []string{"http://server/mcp", "https://user:pass@server/mcp", "https://server/mcp?token=secret", "https://server/other"} {
		if _, err := New(value, "claude"); err == nil {
			t.Fatalf("accepted %s", value)
		}
	}
}
// Verify that a restarted client can restore and refresh its stored credentials
// without reopening the browser.
func TestCredentialsSurviveRestartAndRefreshWithoutBrowser(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("Windows DPAPI")
	}
	s := &Source{path: filepath.Join(t.TempDir(), "tokens.bin"), origin: "https://server.example", saved: credentials{Client: "registered", Refresh: "old-refresh"}}
	s.http = &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		if r.URL.String() != "https://server.example/oauth/token" {
			t.Fatal("unexpected request")
		}
		if err := r.ParseForm(); err != nil {
			t.Fatal(err)
		}
		if r.Form.Get("refresh_token") != "old-refresh" || r.Form.Get("client_id") != "registered" {
			t.Fatal("wrong refresh binding")
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"access_token":"access","refresh_token":"rotated","token_type":"Bearer","expires_in":3600}`))}, nil
	})}
	token, err := s.Token(context.Background())
	if err != nil || token != "access" {
		t.Fatalf("%q %v", token, err)
	}
	raw, err := json.Marshal(s.saved)
	if err != nil {
		t.Fatal(err)
	}
	encrypted, err := protect(raw)
	if err != nil {
		t.Fatal(err)
	}
	if bytes.Contains(encrypted, []byte("rotated")) {
		t.Fatal("refresh token stored as plaintext")
	}
	plain, err := unprotect(encrypted)
	if err != nil {
		t.Fatal(err)
	}
	var restored credentials
	if err = json.Unmarshal(plain, &restored); err != nil {
		t.Fatal(err)
	}
	if restored.Refresh != "rotated" || restored.Client != "registered" || !restored.Expires.After(time.Now()) {
		t.Fatal("credentials not retained")
	}
	encrypted[len(encrypted)-1] ^= 1
	if _, err = unprotect(encrypted); err == nil {
		t.Fatal("accepted modified credentials")
	}
}
