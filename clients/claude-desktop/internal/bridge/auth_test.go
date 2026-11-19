package bridge

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Verify that the bridge forwards a bearer token, redacts it from diagnostics, and
// leaves a failed request for the caller to retry.
func TestBearerForwardingRedactionAndNoReplay(t *testing.T) {
	calls := 0
	invalidated := 0
	secret := "rrw1_" + strings.Repeat("A", 64)
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Header.Get("Authorization") != "Bearer "+secret {
			t.Error("missing bearer token")
		}
		w.Header().Set("WWW-Authenticate", "Bearer "+secret)
		w.WriteHeader(401)
	}))
	defer server.Close()
	directory := t.TempDir()
	capture, err := NewCapture("raw", directory)
	if err != nil {
		t.Fatal(err)
	}
	proxy, err := New(server.URL, capture)
	if err != nil {
		t.Fatal(err)
	}
	proxy.Client = server.Client()
	proxy.out = io.Discard
	proxy.AccessToken = func(context.Context) (string, error) { return secret, nil }
	proxy.InvalidateToken = func() { invalidated++ }
	if err := proxy.forward(context.Background(), []byte(`{"jsonrpc":"2.0","id":1,"method":"tools/list"}`)); err == nil {
		t.Fatal("401 ignored")
	}
	capture.Close()
	if calls != 1 || invalidated != 1 {
		t.Fatalf("request replay or invalidation failure: %d %d", calls, invalidated)
	}
	filepath.WalkDir(directory, func(path string, entry os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !entry.IsDir() {
			data, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			if strings.Contains(string(data), secret) {
				t.Error("bearer token leaked to capture")
			}
		}
		return nil
	})
	proxy.AccessToken = func(context.Context) (string, error) { return "", errors.New("authentication unavailable") }
	if err := proxy.forward(context.Background(), []byte(`{}`)); err == nil {
		t.Fatal("authentication failure ignored")
	}
	if calls != 1 {
		t.Fatal("unauthenticated request forwarded")
	}
}
