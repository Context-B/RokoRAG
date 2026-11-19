package bridge

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// Exercise overlapping MCP requests and verify that responses keep their IDs while
// notifications produce no response.
func TestConcurrentAndNotifications(t *testing.T) {
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var m struct {
			ID int `json:"id"`
		}
		json.NewDecoder(r.Body).Decode(&m)
		if m.ID == 0 {
			w.WriteHeader(202)
			return
		}
		if m.ID == 1 {
			time.Sleep(20 * time.Millisecond)
		}
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": m.ID, "result": map[string]any{}})
	}))
	defer s.Close()
	p, _ := New(s.URL, nil)
	p.Client = s.Client()
	var out bytes.Buffer
	p.out = &out
	var wg sync.WaitGroup
	for _, body := range []string{`{"id":1,"method":"tools/list"}`, `{"id":2,"method":"tools/call"}`, `{"method":"notifications/cancelled","params":{"requestId":1}}`} {
		wg.Add(1)
		go func(b string) {
			defer wg.Done()
			if e := p.forward(context.Background(), []byte(b)); e != nil {
				t.Error(e)
			}
		}(body)
	}
	wg.Wait()
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 2 {
		t.Fatal(out.String())
	}
	seen := map[int]bool{}
	for _, l := range lines {
		var m struct{ ID int }
		if e := json.Unmarshal([]byte(l), &m); e != nil {
			t.Fatal(e)
		}
		seen[m.ID] = true
	}
	if !seen[1] || !seen[2] {
		t.Fatal(seen)
	}
}

// Preserve extension filter arguments and the search tool schema for both
// desktop clients.
func TestExtensionFilterAndSchemaPassThrough(t *testing.T) {
	for _, client := range []string{"claude", "chatgpt"} {
		t.Run(client, func(t *testing.T) {
			call := `{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":"RokoRAG","collection_ids":["22222222-2222-2222-2222-222222222222"],"extensions":["jpg","jpeg"],"limit":50,"max_tokens":16000,"max_excerpts_per_document":3,"exclude_document_ids":["11111111-1111-1111-1111-111111111111"]}}}`
			schema := `{"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"search","inputSchema":{"type":"object","properties":{"extensions":{"type":"array","items":{"type":"string"}}}}}]}}`
			s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				body, _ := io.ReadAll(r.Body)
				w.Header().Set("Content-Type", "application/json")
				if strings.Contains(string(body), `"tools/call"`) {
					if string(body) != call {
						t.Error("bridge changed extension arguments")
					}
					io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{}}`)
				} else {
					io.WriteString(w, schema)
				}
			}))
			defer s.Close()
			p, _ := New(s.URL, nil)
			p.Client, p.LocalClient = s.Client(), client
			var out bytes.Buffer
			p.out = &out
			for _, body := range []string{call, `{"jsonrpc":"2.0","id":2,"method":"tools/list"}`} {
				if err := p.forward(context.Background(), []byte(body)); err != nil {
					t.Fatal(err)
				}
			}
			if !strings.Contains(out.String(), schema) {
				t.Fatal("bridge did not preserve the extension schema")
			}
		})
	}
}
// Feed malformed and oversized messages to the bridge and verify that it rejects
// each at the input boundary.
func TestInvalidAndOversized(t *testing.T) {
	p, _ := New("https://example.test/mcp", nil)
	p.out = io.Discard
	if p.emit([]byte("not JSON")) == nil {
		t.Fatal("accepted malformed JSON")
	}
	if p.Run(context.Background(), strings.NewReader("{bad}\n"), io.Discard) == nil {
		t.Fatal("accepted malformed stdin")
	}
	if p.Run(context.Background(), strings.NewReader(strings.Repeat("x", MaxMessage+1)), io.Discard) == nil {
		t.Fatal("accepted oversized stdin")
	}
}
// Use a server that stalls to verify that the bridge returns control when the
// request deadline expires.
func TestTimeout(t *testing.T) {
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		select {
		case <-r.Context().Done():
		case <-time.After(time.Second):
		}
	}))
	defer s.Close()
	p, _ := New(s.URL, nil)
	p.Client = s.Client()
	p.Client.Timeout = 20 * time.Millisecond
	if e := p.forward(context.Background(), []byte(`{}`)); e == nil {
		t.Fatal("expected timeout")
	}
}

// Exercise the HTTP exchange and verify that the bridge preserves the MCP request
// and response.
func TestTransport(t *testing.T) {
	var received []byte
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		received, _ = io.ReadAll(r.Body)
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Mcp-Session-Id", "test-session")
		io.WriteString(w, `{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-11-25","unknown":true}}`)
	}))
	defer s.Close()
	p, _ := New(s.URL, nil)
	p.Client = s.Client()
	var out bytes.Buffer
	input := `{"jsonrpc":"2.0","id":1,"method":"initialize","extra":{"identity":"untrusted"}}`
	if e := p.Run(context.Background(), strings.NewReader(input+"\n"), &out); e != nil {
		t.Fatal(e)
	}
	if string(received) != input || !strings.Contains(out.String(), `"unknown":true`) || p.session != "test-session" || p.protocol != "2025-11-25" {
		t.Fatalf("lost payload or negotiation: %s", out.String())
	}
}
// Reject authentication failures, redirects, and untrusted TLS certificates.
func TestHTTPSFailures(t *testing.T) {
	for _, status := range []int{401, 403, 302} {
		t.Run(http.StatusText(status), func(t *testing.T) {
			s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Location", "https://example.invalid/")
				w.WriteHeader(status)
			}))
			defer s.Close()
			p, _ := New(s.URL, nil)
			p.Client.Transport = s.Client().Transport
			p.out = io.Discard
			if e := p.forward(context.Background(), []byte(`{"id":1}`)); e == nil {
				t.Fatal("expected failure")
			}
		})
	}
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {}))
	defer s.Close()
	p, _ := New(s.URL, nil)
	if e := p.forward(context.Background(), []byte(`{}`)); e == nil {
		t.Fatal("trusted invalid certificate")
	}
}
// Verify that the bridge reads a JSON-RPC response from an SSE stream.
func TestSSE(t *testing.T) {
	p, _ := New("https://example.test/mcp", nil)
	var out bytes.Buffer
	p.out = &out
	if e := p.sse(strings.NewReader(": heartbeat\n\ndata: {\"jsonrpc\":\"2.0\",\ndata: \"id\":2,\"result\":{}}\n\n")); e != nil {
		t.Fatal(e)
	}
	if !json.Valid(bytes.TrimSpace(out.Bytes())) {
		t.Fatal(out.String())
	}
}
// Bound diagnostic capture retention. Raw mode keeps exact bytes and redacted
// mode omits the captured payload.
func TestCapture(t *testing.T) {
	for _, mode := range []string{"raw", "redacted"} {
		t.Run(mode, func(t *testing.T) {
			dir := t.TempDir()
			c, e := NewCapture(mode, dir)
			if e != nil {
				t.Fatal(e)
			}
			c.Limit = 250
			for i := 0; i < 10; i++ {
				c.Record("stdin", []byte("credential-secret"))
			}
			c.Close()
			files, _ := filepath.Glob(filepath.Join(dir, "*", "*.jsonl"))
			if len(files) > 4 {
				t.Fatal("retention failed")
			}
			b, _ := os.ReadFile(files[len(files)-1])
			if mode == "raw" && !bytes.Contains(b, []byte("Y3JlZGVudGlhbC1zZWNyZXQ=")) {
				t.Fatal("missing exact bytes")
			}
			if mode == "redacted" && bytes.Contains(b, []byte("data")) {
				t.Fatal("data leaked")
			}
		})
	}
}
// Check configuration validation before the bridge attempts a connection.
func TestValidation(t *testing.T) {
	for _, v := range []string{"http://host/mcp", "https://user:secret@host/mcp", "https://host/mcp#x", "https://host/mcp?token=x"} {
		if ValidateURL(v) == nil {
			t.Fatal(v)
		}
	}
}

// Close the input stream with work pending and verify that the bridge cancels the
// in-flight request.
func TestEOFClosesInflight(t *testing.T) {
	started := make(chan struct{})
	stopped := make(chan struct{})
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		close(started)
		select {
		case <-r.Context().Done():
		case <-time.After(3 * time.Second):
		}
		close(stopped)
	}))
	defer s.Close()
	p, _ := New(s.URL, nil)
	p.Client = s.Client()
	input, writer := io.Pipe()
	defer input.Close()
	done := make(chan error, 1)
	go func() { done <- p.Run(context.Background(), input, io.Discard) }()
	io.WriteString(writer, "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}\n")
	select {
	case <-started:
	case <-time.After(3 * time.Second):
		t.Fatal("request did not start")
	}
	writer.Close()
	select {
	case e := <-done:
		if e != nil {
			t.Fatal(e)
		}
	case <-time.After(time.Second):
		t.Fatal("EOF did not stop proxy")
	}
	select {
	case <-stopped:
	case <-time.After(time.Second):
		t.Fatal("upstream not cancelled")
	}
}

// Verify that later MCP calls carry the session and protocol values negotiated
// during initialization.
func TestNegotiatedHeaders(t *testing.T) {
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Mcp-Session-Id") != "session" || r.Header.Get("MCP-Protocol-Version") != "2025-11-25" {
			t.Error("missing negotiated headers")
		}
		w.WriteHeader(202)
	}))
	defer s.Close()
	p, _ := New(s.URL, nil)
	p.Client = s.Client()
	p.session = "session"
	p.protocol = "2025-11-25"
	p.out = io.Discard
	if e := p.forward(context.Background(), []byte(`{"method":"notifications/initialized"}`)); e != nil {
		t.Fatal(e)
	}
}
