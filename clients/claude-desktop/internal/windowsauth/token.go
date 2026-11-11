// Package windowsauth obtains short-lived RokoRAG access tokens by authenticating
// the current Windows user to Native. Tokens never leave memory except in HTTPS.
package windowsauth

import (
	"context"
	"errors"
	"net/url"
	"strings"
	"time"
)

type Token struct {
	AccessToken string `json:"access_token"`
	Type        string `json:"token_type"`
	ExpiresIn   int    `json:"expires_in"`
}
type Fetch func(context.Context) (Token, error)

// ValidateNativeTarget accepts only a Windows HTTP service name, not a URL,
// credentials, a port, or an arbitrary SSPI service class.
func ValidateNativeTarget(value string) error {
	if !strings.HasPrefix(value, "HTTP/") || len(value) > 258 {
		return errors.New("invalid Native service identity")
	}
	for _, label := range strings.Split(strings.TrimPrefix(value, "HTTP/"), ".") {
		if len(label) == 0 || len(label) > 63 {
			return errors.New("invalid Native machine name")
		}
		for _, c := range label {
			if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '_') {
				return errors.New("invalid Native machine name")
			}
		}
	}
	return nil
}

// Source serializes renewals and retains no password or refresh token.
type Source struct {
	gate    chan struct{}
	fetch   Fetch
	token   string
	expires time.Time
	now     func() time.Time
}

func NewSource(fetch Fetch) *Source {
	return &Source{gate: make(chan struct{}, 1), fetch: fetch, now: time.Now}
}
func (s *Source) Token(ctx context.Context) (string, error) {
	select {
	case s.gate <- struct{}{}:
	case <-ctx.Done():
		return "", ctx.Err()
	}
	defer func() { <-s.gate }()
	if s.token != "" && s.now().Add(30*time.Second).Before(s.expires) {
		return s.token, nil
	}
	s.token = ""
	started := s.now()
	value, err := s.fetch(ctx)
	if err != nil {
		return "", err
	}
	if value.Type != "Bearer" || value.ExpiresIn < 60 || value.ExpiresIn > 300 || len(value.AccessToken) != 69 || !strings.HasPrefix(value.AccessToken, "rrw1_") || strings.ContainsAny(value.AccessToken, " \r\n\t") {
		return "", errors.New("Native returned an invalid Windows session")
	}
	s.token = value.AccessToken
	s.expires = started.Add(time.Duration(value.ExpiresIn) * time.Second)
	return s.token, nil
}
func (s *Source) Invalidate() { s.gate <- struct{}{}; s.token = ""; s.expires = time.Time{}; <-s.gate }
func ValidateEndpoint(value string) error {
	u, err := url.Parse(value)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || u.Path != "/auth/windows/token" {
		return errors.New("auth-url must be an HTTPS /auth/windows/token endpoint without credentials, query or fragment")
	}
	return nil
}

// MCPEndpoint derives authentication from the same origin as the MCP resource.
func MCPEndpoint(resource string) (string, error) {
	u, err := url.Parse(resource)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || u.Path != "/mcp" || u.RawPath != "" {
		return "", errors.New("Windows authentication requires a canonical HTTPS /mcp URL")
	}
	u.Path = "/oauth/windows"
	return u.String(), nil
}
