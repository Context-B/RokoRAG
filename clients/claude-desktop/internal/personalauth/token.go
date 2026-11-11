// Package personalauth authorizes a local bridge through the system browser.
// Registration and tokens are protected for the current Windows user.
package personalauth

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

type credentials struct {
	Client  string    `json:"client_id"`
	Access  string    `json:"access_token"`
	Refresh string    `json:"refresh_token"`
	Expires time.Time `json:"expires"`
}
type Source struct {
	mu                             sync.Mutex
	forceRefresh                   bool
	endpoint, origin, client, path string
	http                           *http.Client
	saved                          credentials
}

func New(endpoint, client string) (*Source, error) {
	u, err := url.Parse(endpoint)
	if err != nil || u.Scheme != "https" || u.Host == "" || u.User != nil || u.Path != "/mcp" || u.RawQuery != "" || u.Fragment != "" || u.RawPath != "" {
		return nil, errors.New("OAuth requires a canonical HTTPS /mcp address")
	}
	if client != "claude" && client != "chatgpt" {
		return nil, errors.New("unknown desktop client")
	}
	base, err := os.UserConfigDir()
	if err != nil {
		return nil, err
	}
	key := sha256.Sum256([]byte(endpoint + "\n" + client))
	s := &Source{endpoint: endpoint, origin: "https://" + u.Host, client: client, path: filepath.Join(base, "RokoRAG", "oauth", hex.EncodeToString(key[:])+".bin"),
		http: &http.Client{Timeout: 30 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
	raw, err := os.ReadFile(s.path)
	if err == nil {
		plain, e := unprotect(raw)
		if e != nil {
			return nil, errors.New("Cannot unlock saved RokoRAG credentials")
		}
		defer clear(plain)
		if json.Unmarshal(plain, &s.saved) != nil {
			return nil, errors.New("Invalid saved RokoRAG credentials")
		}
	} else if !os.IsNotExist(err) {
		return nil, err
	}
	return s, nil
}
func (s *Source) persist() error {
	plain, err := json.Marshal(s.saved)
	if err != nil {
		return err
	}
	defer clear(plain)
	protected, err := protect(plain)
	if err != nil {
		return err
	}
	if err = os.MkdirAll(filepath.Dir(s.path), 0700); err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(s.path), ".oauth-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(protected); err != nil {
		f.Close()
		return err
	}
	if err = f.Close(); err != nil {
		return err
	}
	return replace(f.Name(), s.path)
}
func (s *Source) request(ctx context.Context, path, kind string, body io.Reader, out any) error {
	req, err := http.NewRequestWithContext(ctx, "POST", s.origin+path, body)
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", kind)
	response, err := s.http.Do(req)
	if err != nil {
		return errors.New("RokoRAG sign-in service is unavailable")
	}
	defer response.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(response.Body, 65537))
	if err != nil || len(raw) > 65536 {
		return errors.New("Invalid authorization response")
	}
	if response.StatusCode != 200 && response.StatusCode != 201 {
		var failure struct {
			Error string `json:"error"`
		}
		_ = json.Unmarshal(raw, &failure)
		if failure.Error == "invalid_grant" {
			return errRevoked
		}
		return fmt.Errorf("RokoRAG authorization failed (HTTP %d)", response.StatusCode)
	}
	return json.Unmarshal(raw, out)
}

var errRevoked = errors.New("RokoRAG authorization has expired or been revoked")

func (s *Source) exchange(ctx context.Context, fields url.Values) error {
	var result struct {
		Access  string `json:"access_token"`
		Refresh string `json:"refresh_token"`
		Type    string `json:"token_type"`
		Expires int    `json:"expires_in"`
	}
	fields.Set("client_id", s.saved.Client)
	if err := s.request(ctx, "/oauth/token", "application/x-www-form-urlencoded", strings.NewReader(fields.Encode()), &result); err != nil {
		return err
	}
	if result.Access == "" || !strings.EqualFold(result.Type, "Bearer") || result.Expires <= 0 || result.Expires > 86400 {
		return errors.New("Invalid RokoRAG token response")
	}
	s.saved.Access = result.Access
	s.saved.Expires = time.Now().Add(time.Duration(result.Expires) * time.Second)
	if result.Refresh != "" {
		s.saved.Refresh = result.Refresh
	}
	return s.persist()
}
func (s *Source) Token(ctx context.Context) (string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	unlock, err := lockCredentials(ctx, s.path)
	if err != nil {
		return "", err
	}
	defer unlock()
	if raw, err := os.ReadFile(s.path); err == nil {
		plain, err := unprotect(raw)
		if err != nil {
			return "", errors.New("Cannot unlock saved RokoRAG credentials")
		}
		err = json.Unmarshal(plain, &s.saved)
		clear(plain)
		if err != nil {
			return "", errors.New("Invalid saved RokoRAG credentials")
		}
	} else if !os.IsNotExist(err) {
		return "", err
	}
	if s.forceRefresh {
		s.saved.Access = ""
		s.forceRefresh = false
	}
	if s.saved.Access != "" && time.Now().Add(30*time.Second).Before(s.saved.Expires) {
		return s.saved.Access, nil
	}
	if s.saved.Refresh != "" {
		err := s.exchange(ctx, url.Values{"grant_type": {"refresh_token"}, "refresh_token": {s.saved.Refresh}})
		if err == nil {
			return s.saved.Access, nil
		}
		if !errors.Is(err, errRevoked) {
			return "", err
		}
		s.saved.Access = ""
		s.saved.Refresh = ""
		if err = s.persist(); err != nil {
			return "", err
		}
	}
	if err := s.login(ctx); err != nil {
		return "", err
	}
	return s.saved.Access, nil
}
func (s *Source) Invalidate() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.saved.Access = ""
	s.saved.Expires = time.Time{}
	s.forceRefresh = true
}
func random() string {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return base64.RawURLEncoding.EncodeToString(b)
}
func (s *Source) login(parent context.Context) error {
	ctx, cancel := context.WithTimeout(parent, 5*time.Minute)
	defer cancel()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return err
	}
	defer listener.Close()
	callbackPath := "/rokorag/" + s.client + "/callback"
	callback := "http://" + listener.Addr().String() + callbackPath
	// Register this concrete loopback port; authorize and redeem with that exact URI.
	registration, _ := json.Marshal(map[string]any{"redirect_uris": []string{callback}, "token_endpoint_auth_method": "none"})
	var client struct {
		ID string `json:"client_id"`
	}
	if err = s.request(ctx, "/oauth/register", "application/json", bytes.NewReader(registration), &client); err != nil {
		return err
	}
	if client.ID == "" {
		return errors.New("Registration did not return a client ID")
	}
	s.saved.Client = client.ID
	verifier, state := random(), random()
	challenge := sha256.Sum256([]byte(verifier))
	codes := make(chan string, 1)
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Referrer-Policy", "no-referrer")
		if r.Method != "GET" || r.URL.Path != callbackPath || r.Host != listener.Addr().String() {
			http.Error(w, "Not found", 404)
			return
		}
		values := r.URL.Query()
		if len(values["state"]) != 1 || subtle.ConstantTimeCompare([]byte(values.Get("state")), []byte(state)) != 1 {
			http.Error(w, "Invalid sign-in transaction", 400)
			return
		}
		if len(values["code"]) != 1 || values.Get("code") == "" || len(values.Get("code")) > 16384 {
			http.Error(w, "Sign-in did not complete. Return to your chat client and retry.", 400)
			return
		}
		select {
		case codes <- values.Get("code"):
			fmt.Fprint(w, "RokoRAG sign-in received. You can return to your chat client.")
		default:
			http.Error(w, "This sign-in was already received", 409)
		}
	})
	server := &http.Server{Handler: handler, ReadHeaderTimeout: 5 * time.Second}
	defer server.Close()
	go func() { _ = server.Serve(listener) }()
	query := url.Values{"client_id": {client.ID}, "redirect_uri": {callback}, "response_type": {"code"}, "scope": {"rokorag.search offline_access"}, "state": {state}, "resource": {s.endpoint}, "code_challenge": {base64.RawURLEncoding.EncodeToString(challenge[:])}, "code_challenge_method": {"S256"}}
	if err = openBrowser(s.origin + "/oauth/authorize?" + query.Encode()); err != nil {
		return err
	}
	select {
	case code := <-codes:
		return s.exchange(ctx, url.Values{"grant_type": {"authorization_code"}, "code": {code}, "code_verifier": {verifier}, "redirect_uri": {callback}, "resource": {s.endpoint}})
	case <-ctx.Done():
		return errors.New("RokoRAG sign-in timed out or was cancelled")
	}
}
