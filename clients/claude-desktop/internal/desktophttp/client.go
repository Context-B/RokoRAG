// Package desktophttp connects the desktop bridge to the configured HTTPS gateway.
package desktophttp

import (
	"context"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

// New keeps TLS verification and the HTTP Host bound to the configured URL.
// On the server workstation, its name can resolve to a WSL virtual adapter
// that accepts TCP but never completes TLS. Try the published loopback port
// first for that workstation's own name. Other hosts use the system resolver.
func New(endpoint *url.URL, timeout time.Duration) *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	hostname, err := os.Hostname()
	if err == nil && strings.EqualFold(endpoint.Hostname(), hostname) {
		port := endpoint.Port()
		if port == "" {
			port = "443"
		}
		target := net.JoinHostPort(endpoint.Hostname(), port)
		dial := transport.DialContext
		transport.DialContext = func(ctx context.Context, network, address string) (net.Conn, error) {
			if strings.EqualFold(address, target) {
				if conn, err := dial(ctx, network, net.JoinHostPort("127.0.0.1", port)); err == nil {
					return conn, nil
				}
			}
			return dial(ctx, network, address)
		}
	}
	return &http.Client{Transport: transport, Timeout: timeout, CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
}
