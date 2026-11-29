// Package bridge connects Claude Desktop's local MCP stdio transport to the
// RokoRAG MCP server's HTTPS Streamable HTTP endpoint. It preserves JSON-RPC
// payloads, forwards notifications, and serializes upstream responses to stdout.
// It implements POST JSON/SSE exchanges for the current RokoRAG server, not a
// persistent GET subscription stream. An optional token source supplies Native
// Windows sessions without exposing credentials to Claude or diagnostic capture.
package bridge

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net/http"
	"net/url"
	"os"
	"rokorag/claude-desktop/internal/desktophttp"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const MaxMessage = 8 * 1024 * 1024

// Proxy bridges one local client connection to a configured RokoRAG endpoint,
// retaining negotiated protocol/session headers and optional diagnostic capture.
type Proxy struct {
	URL         string
	LocalClient string
	Client      *http.Client
	Capture     *Capture
	// AccessToken supplies an in-memory Native Windows session before each request.
	AccessToken       func(context.Context) (string, error)
	InvalidateToken   func()
	out               io.Writer
	outputMu          sync.Mutex
	stateMu           sync.Mutex
	session, protocol string
	sequence          atomic.Uint64
}

type capturedReader struct {
	source   io.Reader
	capture  *Capture
	kind     string
	exchange uint64
}

func (r capturedReader) Read(b []byte) (int, error) {
	n, e := r.source.Read(b)
	if n > 0 {
		r.capture.Record(r.kind, map[string]any{"exchange": r.exchange, "bytes": b[:n]})
	}
	return n, e
}

// ValidateURL rejects endpoints that would bypass HTTPS or embed credentials.
func ValidateURL(value string) error {
	u, e := url.Parse(value)
	if e != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil || u.Fragment != "" || u.RawQuery != "" {
		return errors.New("url must be a full HTTPS MCP endpoint without credentials, query, or fragment")
	}
	return nil
}

// New creates a proxy with system TLS trust, a request timeout, and no redirects.
func New(endpoint string, c *Capture) (*Proxy, error) {
	if e := ValidateURL(endpoint); e != nil {
		return nil, e
	}
	u, _ := url.Parse(endpoint) // ValidateURL checked the endpoint above.
	return &Proxy{URL: endpoint, Capture: c, Client: desktophttp.New(u, 2*time.Minute)}, nil
}
func (p *Proxy) emit(b []byte) error {
	if !json.Valid(b) {
		return errors.New("upstream returned invalid JSON")
	}
	var compact bytes.Buffer
	if e := json.Compact(&compact, b); e != nil {
		return e
	}
	p.outputMu.Lock()
	defer p.outputMu.Unlock()
	wire := append(compact.Bytes(), '\n')
	p.Capture.Record("stdout", wire)
	_, e := p.out.Write(wire)
	return e
}
func (p *Proxy) failure(id json.RawMessage, err error) {
	if len(id) == 0 {
		return
	}
	b, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": id, "error": map[string]any{"code": -32000, "message": err.Error()}})
	_ = p.emit(b)
}

// Run forwards MCP messages until input closes or fails. Initialization finishes
// before later requests use its negotiated headers; EOF cancels in-flight work.
func (p *Proxy) Run(ctx context.Context, in io.Reader, out io.Writer) error {
	p.out = out
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	var wg sync.WaitGroup
	defer func() { cancel(); wg.Wait() }()
	scanner := bufio.NewScanner(capturedReader{source: in, capture: p.Capture, kind: "stdin_bytes"})
	scanner.Buffer(make([]byte, 4096), MaxMessage)
	slots := make(chan struct{}, 32)
	for scanner.Scan() {
		line := append([]byte(nil), scanner.Bytes()...)
		p.Capture.Record("stdin", line)
		var msg struct {
			ID     json.RawMessage `json:"id"`
			Method string          `json:"method"`
		}
		if e := json.Unmarshal(line, &msg); e != nil {
			return errors.New("invalid JSON on stdin")
		}
		work := func() {
			if e := p.forward(ctx, line); e != nil {
				p.Capture.Record("transport_error", e.Error())
				fmt.Fprintln(os.Stderr, "rokorag proxy:", e)
				p.failure(msg.ID, e)
			}
		}
		// Initialization completes before subsequent messages can use negotiated headers.
		if msg.Method == "initialize" || msg.Method == "notifications/initialized" {
			work()
			continue
		}
		select {
		case slots <- struct{}{}:
		case <-ctx.Done():
			return ctx.Err()
		}
		wg.Add(1)
		go func() { defer wg.Done(); defer func() { <-slots }(); work() }()
	}
	return scanner.Err()
}
func (p *Proxy) forward(ctx context.Context, body []byte) error {
	exchange := p.sequence.Add(1)
	req, e := http.NewRequestWithContext(ctx, "POST", p.URL, bytes.NewReader(body))
	if e != nil {
		return errors.New("cannot create upstream request")
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	if p.LocalClient == "chatgpt" {
		req.Header.Set("X-RokoRAG-Local-Client", "chatgpt")
	}
	p.stateMu.Lock()
	if p.session != "" {
		req.Header.Set("Mcp-Session-Id", p.session)
	}
	if p.protocol != "" {
		req.Header.Set("MCP-Protocol-Version", p.protocol)
	}
	p.stateMu.Unlock()
	p.Capture.Record("http_request", map[string]any{"exchange": exchange, "url": p.URL, "headers": req.Header, "body": body})
	if p.AccessToken != nil {
		token, err := p.AccessToken(ctx)
		if err != nil {
			return err
		}
		req.Header.Set("Authorization", "Bearer "+token)
	}
	res, e := p.Client.Do(req)
	if e != nil {
		p.Capture.Record("http_failure", map[string]any{"exchange": exchange, "error": e.Error()})
		return errors.New("HTTPS request failed (see local connectivity and certificate configuration)")
	}
	defer res.Body.Close()
	if res.StatusCode == 401 && p.InvalidateToken != nil {
		p.InvalidateToken()
	}
	p.Capture.Record("http_response", map[string]any{"exchange": exchange, "status": res.StatusCode, "headers": captureHeaders(res.Header)})
	reader := capturedReader{source: res.Body, capture: p.Capture, kind: "http_response_bytes", exchange: exchange}
	defer func() {
		p.Capture.Record("http_trailers", map[string]any{"exchange": exchange, "headers": captureHeaders(res.Trailer)})
	}()
	if res.StatusCode < 200 || res.StatusCode >= 300 {
		b, _ := io.ReadAll(io.LimitReader(reader, MaxMessage+1))
		if len(b) > MaxMessage {
			p.Capture.Record("http_capture_truncated", map[string]any{"exchange": exchange, "limit": MaxMessage})
		}
		return fmt.Errorf("upstream HTTP %d", res.StatusCode)
	}
	p.stateMu.Lock()
	if s := res.Header.Get("Mcp-Session-Id"); s != "" {
		p.session = s
	}
	p.stateMu.Unlock()
	if res.StatusCode == 202 || res.StatusCode == 204 {
		_, _ = io.Copy(io.Discard, io.LimitReader(reader, MaxMessage+1))
		return nil
	}
	media, _, _ := mime.ParseMediaType(res.Header.Get("Content-Type"))
	if media == "text/event-stream" {
		return p.sse(reader)
	}
	if media != "application/json" {
		b, _ := io.ReadAll(io.LimitReader(reader, MaxMessage+1))
		if len(b) > MaxMessage {
			p.Capture.Record("http_capture_truncated", map[string]any{"exchange": exchange, "limit": MaxMessage})
		}
		return errors.New("unsupported upstream content type")
	}
	b, e := io.ReadAll(io.LimitReader(reader, MaxMessage+1))
	if e != nil {
		return errors.New("upstream read failed")
	}
	if len(b) > MaxMessage {
		p.Capture.Record("http_capture_truncated", map[string]any{"exchange": exchange, "limit": MaxMessage})
		return errors.New("upstream message exceeds limit")
	}
	return p.message(b)
}

// Even raw diagnostics exclude transport credentials and authentication proofs.
func captureHeaders(headers http.Header) http.Header {
	copy := headers.Clone()
	for _, name := range []string{"Authorization", "Proxy-Authorization", "WWW-Authenticate", "Proxy-Authenticate", "Cookie", "Set-Cookie", "X-RokoRAG-Windows-Proof"} {
		if copy.Get(name) != "" {
			copy.Set(name, "[REDACTED]")
		}
	}
	return copy
}
func (p *Proxy) message(b []byte) error {
	var m struct {
		Result struct {
			Protocol string `json:"protocolVersion"`
		} `json:"result"`
	}
	if json.Unmarshal(b, &m) == nil && m.Result.Protocol != "" {
		p.stateMu.Lock()
		p.protocol = m.Result.Protocol
		p.stateMu.Unlock()
	}
	return p.emit(b)
}
func (p *Proxy) sse(r io.Reader) error {
	scanner := bufio.NewScanner(r)
	scanner.Buffer(make([]byte, 4096), MaxMessage)
	var data []string
	size := 0
	for scanner.Scan() {
		line := scanner.Text()
		p.Capture.Record("http_sse_line", []byte(line))
		if line == "" {
			if len(data) > 0 {
				payload := []byte(strings.Join(data, "\n"))
				if e := p.message(payload); e != nil {
					return e
				}
				// A POST stream is complete once its JSON-RPC response arrives.
				var message map[string]json.RawMessage
				if json.Unmarshal(payload, &message) == nil && message["id"] != nil && (message["result"] != nil || message["error"] != nil) {
					return nil
				}
			}
			data = nil
			size = 0
			continue
		}
		if strings.HasPrefix(line, "data:") {
			value := strings.TrimPrefix(line, "data:")
			value = strings.TrimPrefix(value, " ")
			size += len(value)
			if size > MaxMessage {
				return errors.New("SSE event exceeds limit")
			}
			data = append(data, value)
		}
	}
	return scanner.Err()
}
