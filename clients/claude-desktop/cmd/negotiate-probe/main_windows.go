//go:build windows

// negotiate-probe tests whether the current Windows credentials can authenticate
// the Claude Desktop proxy to an isolated HTTPS receiver. It never reads passwords
// or prints authentication tokens and is not included in production MCP bundles.
package main

import (
	"bufio"
	"crypto/tls"
	"encoding/base64"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"github.com/alexbrainman/sspi/negotiate"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

func main() {
	address := flag.String("url", "", "HTTPS identity endpoint")
	spn := flag.String("spn", "", "Service principal name (default HTTP/hostname)")
	expected := flag.String("expect-sid", "", "Required receiver-side user SID")
	parallel := flag.Int("parallel", 1, "Independent simultaneous connections (1..16)")
	repeat := flag.Int("repeat", 2, "Authenticated requests per connection (1..100)")
	flag.Parse()
	u, err := url.Parse(*address)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil || u.Fragment != "" || *expected == "" || *parallel < 1 || *parallel > 16 || *repeat < 1 || *repeat > 100 {
		fmt.Fprintln(os.Stderr, "Supply --url https://host:port/identity --expect-sid S-1-...; invalid options")
		os.Exit(2)
	}
	if *spn == "" {
		*spn = "HTTP/" + u.Hostname()
	}
	var wg sync.WaitGroup
	results := make(chan error, *parallel)
	for i := 0; i < *parallel; i++ {
		wg.Add(1)
		go func() { defer wg.Done(); results <- probe(u, *spn, *expected, *repeat) }()
	}
	wg.Wait()
	close(results)
	failed := false
	for err := range results {
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			failed = true
		}
	}
	if failed {
		os.Exit(1)
	}
}

func probe(u *url.URL, spn, expected string, repeat int) error {
	port := u.Port()
	if port == "" {
		port = "443"
	}
	conn, err := tls.DialWithDialer(&net.Dialer{Timeout: 10 * time.Second}, "tcp", net.JoinHostPort(u.Hostname(), port), &tls.Config{ServerName: u.Hostname(), MinVersion: tls.VersionTLS12, NextProtos: []string{"http/1.1"}})
	if err != nil {
		return err
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(30 * time.Second))
	reader := bufio.NewReader(conn)
	exchange := func(token []byte) (*http.Response, []byte, error) {
		request, _ := http.NewRequest("GET", u.String(), nil)
		if len(token) > 0 {
			request.Header.Set("Authorization", "Negotiate "+base64.StdEncoding.EncodeToString(token))
		}
		if err := request.Write(conn); err != nil {
			return nil, nil, err
		}
		response, err := http.ReadResponse(reader, request)
		if err != nil {
			return nil, nil, err
		}
		body, err := io.ReadAll(io.LimitReader(response.Body, 65537))
		response.Body.Close()
		if len(body) > 65536 {
			return nil, nil, errors.New("response exceeds diagnostic size limit")
		}
		return response, body, err
	}
	response, _, err := exchange(nil)
	if err != nil {
		return err
	}
	if response.StatusCode != 401 || !strings.EqualFold(strings.TrimSpace(response.Header.Get("WWW-Authenticate")), "Negotiate") {
		return fmt.Errorf("expected initial Negotiate challenge; HTTP %d", response.StatusCode)
	}
	credentials, err := negotiate.AcquireCurrentUserCredentials()
	if err != nil {
		return err
	}
	defer credentials.Release()
	context, token, err := negotiate.NewClientContext(credentials, spn)
	if err != nil {
		return err
	}
	defer context.Release()
	var body []byte
	complete := false
	for round := 0; round < 5; round++ {
		response, body, err = exchange(token)
		if err != nil {
			return err
		}
		challenge := response.Header.Get("WWW-Authenticate")
		if strings.HasPrefix(strings.ToLower(challenge), "negotiate ") {
			incoming, decodeErr := base64.StdEncoding.DecodeString(challenge[10:])
			if decodeErr != nil {
				return errors.New("invalid Negotiate challenge")
			}
			complete, token, err = context.Update(incoming)
			if err != nil {
				return err
			}
		} else {
			token = nil
		}
		if response.StatusCode == 200 {
			if !complete || len(token) > 0 {
				return errors.New("server success before client context completed")
			}
			break
		}
		if response.StatusCode != 401 || len(token) == 0 {
			return fmt.Errorf("authentication failed: HTTP %d", response.StatusCode)
		}
	}
	if response.StatusCode != 200 {
		return errors.New("authentication round limit exceeded")
	}
	connection := ""
	for i := 0; i < repeat; i++ {
		if i > 0 {
			response, body, err = exchange(nil)
			if err != nil {
				return err
			}
			if response.StatusCode != 200 {
				return fmt.Errorf("retained connection HTTP %d", response.StatusCode)
			}
		}
		var identity struct {
			SID        string `json:"sid"`
			Connection string `json:"connection"`
			Checks     []struct {
				File   string `json:"file"`
				Native string `json:"nativeDecision"`
				Token  string `json:"tokenDecision"`
			} `json:"checks"`
		}
		if err = json.Unmarshal(body, &identity); err != nil {
			return err
		}
		if identity.SID != expected {
			return fmt.Errorf("identity mismatch: expected %s received %s", expected, identity.SID)
		}
		if i > 0 && identity.Connection != connection {
			return errors.New("backend connection changed")
		}
		connection = identity.Connection
		if len(identity.Checks) != 2 {
			return errors.New("missing fixture checks")
		}
		for _, check := range identity.Checks {
			want := "Deny"
			if check.File == "allow.txt" {
				want = "Allow"
			}
			if check.Native != want || check.Token != want {
				return fmt.Errorf("fixture %s: native=%s token=%s expected=%s", check.File, check.Native, check.Token, want)
			}
		}
		fmt.Println(string(body))
	}
	return nil
}
