// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

// A static launcher lets upstream images consume Swarm secret files without
// putting credential values in the service specification or requiring a shell.
package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"syscall"
	"time"
)

var placeholder = regexp.MustCompile(`@@SECRET:([A-Z0-9_]+)@@`)

func main() {
	if len(os.Args) > 2 && os.Args[1] == "--probe-dns" {
		for _, host := range os.Args[2:] {
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			addresses, err := net.DefaultResolver.LookupHost(ctx, host)
			cancel()
			if err != nil {
				fmt.Printf("Public hostname %s cannot be resolved inside Docker: %v\n", host, err)
				os.Exit(1)
			}
			fmt.Printf("Public hostname %s resolves inside Docker: %s\n", host, strings.Join(addresses, ", "))
		}
		return
	}
	if len(os.Args) == 3 && os.Args[1] == "--probe-gateway" {
		if err := probeGateway(os.Args[2]); err != nil {
			fmt.Println("Native gateway check failed: " + err.Error())
			os.Exit(1)
		}
		fmt.Println("Native gateway HTTP and gRPC checks passed.")
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "--probe-native" {
		if err := probeNative(os.Args[2:]); err != nil {
			fmt.Println("Native container check failed: " + err.Error())
			os.Exit(1)
		}
		fmt.Println("Native container check passed.")
		return
	}
	var templates map[string]string
	if err := json.Unmarshal([]byte(os.Getenv("ROKORAG_SECRET_ENV")), &templates); err != nil {
		fail("invalid secret environment mapping")
	}
	for key, template := range templates {
		value := placeholder.ReplaceAllStringFunc(template, func(token string) string {
			name := placeholder.FindStringSubmatch(token)[1]
			data, err := os.ReadFile("/run/secrets/" + name)
			if err != nil {
				fail("cannot read required secret " + name)
			}
			value := string(data)
			if strings.Contains(template, "://") {
				value = url.QueryEscape(value)
				value = strings.ReplaceAll(value, "+", "%20")
			}
			return value
		})
		if err := os.Setenv(key, value); err != nil {
			fail("invalid environment key")
		}
	}
	os.Unsetenv("ROKORAG_SECRET_ENV")
	if len(os.Args) < 2 {
		fail("missing application command")
	}
	path, err := exec.LookPath(os.Args[1])
	if err != nil {
		fail("application executable not found")
	}
	if err := syscall.Exec(path, os.Args[1:], os.Environ()); err != nil {
		fail("cannot start application")
	}
}

func probeGateway(address string) error {
	for _, grpc := range []bool{false, true} {
		transport := &http.Transport{DialContext: (&net.Dialer{Timeout: 5 * time.Second}).DialContext}
		if grpc {
			transport.Protocols = new(http.Protocols)
			transport.Protocols.SetUnencryptedHTTP2(true)
		}
		client := &http.Client{Transport: transport, Timeout: 15 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
		method, path := "GET", "/controller/v1/storage-sources/recovery"
		var payload []byte
		if grpc {
			method, path = "POST", "/grpc.health.v1.Health/Check"
			service := "rokorag.native.v1.AgentControl"
			payload = append([]byte{0, 0, 0, 0, byte(len(service) + 2), 10, byte(len(service))}, []byte(service)...)
		}
		request, err := http.NewRequest(method, address+path, bytes.NewReader(payload))
		if err != nil {
			return fmt.Errorf("invalid gateway address")
		}
		if grpc {
			request.Header.Set("Content-Type", "application/grpc")
			request.Header.Set("TE", "trailers")
		}
		response, err := client.Do(request)
		if err != nil {
			return fmt.Errorf("gateway request failed: %v", err)
		}
		body, readErr := io.ReadAll(io.LimitReader(response.Body, 1024*1024))
		response.Body.Close()
		transport.CloseIdleConnections()
		fmt.Printf("Native gateway %s: HTTP %d\n", path, response.StatusCode)
		if readErr != nil || response.StatusCode != 200 {
			return fmt.Errorf("gateway upstream unavailable (HTTP %d); inspect native-gateway logs", response.StatusCode)
		}
		if grpc && (response.Trailer.Get("Grpc-Status") != "0" || !bytes.Equal(body, []byte{0, 0, 0, 0, 2, 8, 1})) {
			return fmt.Errorf("Native gRPC health is not SERVING (status %s)", response.Trailer.Get("Grpc-Status"))
		}
	}
	client := &http.Client{Timeout: 5 * time.Second}
	response, err := client.Get(address + "/pairing/v3/root")
	if err != nil {
		return fmt.Errorf("gateway deny-route check failed")
	}
	response.Body.Close()
	if response.StatusCode != 403 {
		return fmt.Errorf("gateway exposed a pairing administration route")
	}
	if err := probeGatewayAudit(address); err != nil {
		return fmt.Errorf("Native audit check failed: %w", err)
	}
	return nil
}

// Keep the scratch-image probe dependency-free. These are the six string fields
// of SubmitAuditRequest; the sole response field is the confirmed event UUID.
func probeGatewayAudit(address string) error {
	newUUID := func() (string, error) {
		var id [16]byte
		if _, err := rand.Read(id[:]); err != nil {
			return "", err
		}
		id[6] = (id[6] & 0x0f) | 0x40
		id[8] = (id[8] & 0x3f) | 0x80
		return fmt.Sprintf("%x-%x-%x-%x-%x", id[:4], id[4:6], id[6:8], id[8:10], id[10:]), nil
	}
	event, err := newUUID()
	if err != nil {
		return fmt.Errorf("cannot generate audit event reference")
	}
	operation, err := newUUID()
	if err != nil {
		return fmt.Errorf("cannot generate audit operation reference")
	}
	var payload []byte
	for i, value := range []string{event, operation, "transport.probe", "observed", "SETUP_VERIFICATION", "setup"} {
		payload = append(payload, byte((i+1)*8+2), byte(len(value)))
		payload = append(payload, []byte(value)...)
	}
	frame := make([]byte, 5)
	binary.BigEndian.PutUint32(frame[1:], uint32(len(payload)))
	frame = append(frame, payload...)
	transport := &http.Transport{DialContext: (&net.Dialer{Timeout: 5 * time.Second}).DialContext}
	transport.Protocols = new(http.Protocols)
	transport.Protocols.SetUnencryptedHTTP2(true)
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, Timeout: 5 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	request, err := http.NewRequest("POST", address+"/rokorag.native.v1.Audit/Submit", bytes.NewReader(frame))
	if err != nil {
		return fmt.Errorf("invalid gateway audit address")
	}
	request.Header.Set("Content-Type", "application/grpc")
	request.Header.Set("TE", "trailers")
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("audit connectivity failed; check gateway/Native availability; recording may be uncertain")
	}
	defer response.Body.Close()
	body, readErr := io.ReadAll(io.LimitReader(response.Body, 4096))
	if response.StatusCode != 200 {
		return fmt.Errorf("audit endpoint returned HTTP %d; check gateway routing and authentication", response.StatusCode)
	}
	status := response.Trailer.Get("Grpc-Status")
	if status == "" {
		status = response.Header.Get("Grpc-Status")
	}
	if status != "0" {
		switch status {
		case "16":
			return fmt.Errorf("Native rejected the application identity; verify pairing in setup")
		case "7":
			return fmt.Errorf("audit access denied; check gateway Audit.Submit routing and application authorization")
		case "12":
			return fmt.Errorf("audit endpoint not implemented; use matching Native and Docker releases")
		case "14":
			message := response.Trailer.Get("Grpc-Message")
			if message == "" {
				message = response.Header.Get("Grpc-Message")
			}
			decoded, _ := url.PathUnescape(message)
			if decoded == "Windows audit recording could not be confirmed." {
				return fmt.Errorf("Windows audit recording unavailable; check channel settings and service-account permissions")
			}
		}
		return fmt.Errorf("audit confirmation unavailable (gRPC %s); inspect gateway and Native diagnostics", status)
	}
	expected := append([]byte{0, 0, 0, 0, 38, 10, 36}, []byte(event)...)
	if readErr != nil || !bytes.Equal(body, expected) {
		return fmt.Errorf("Native did not acknowledge the submitted audit event UUID")
	}
	fmt.Printf("Native gateway audit recording confirmed: %s\n", event)
	return nil
}

func probeNative(args []string) error {
	if len(args) != 2 {
		return fmt.Errorf("endpoint and expected TLS identity are required")
	}
	u, err := url.Parse(args[0])
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.User != nil {
		return fmt.Errorf("invalid Native endpoint")
	}
	host := u.Hostname()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	fmt.Printf("Resolving Native host %s inside Docker...\n", host)
	addresses, err := net.DefaultResolver.LookupHost(ctx, host)
	if err != nil {
		return fmt.Errorf("host not found: %s cannot be resolved inside Docker. Containers do not inherit the host's /etc/hosts; use a reachable IP or container-resolvable DNS name", host)
	}
	fmt.Printf("Native resolved addresses: %s\n", strings.Join(addresses, ", "))
	root, err := os.ReadFile("/identity/root.pem")
	if err != nil {
		return fmt.Errorf("cannot read saved Native trust root")
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(root) {
		return fmt.Errorf("invalid saved Native trust root")
	}
	cert, err := tls.LoadX509KeyPair("/identity/client.pem", "/identity/key.pem")
	if err != nil {
		return fmt.Errorf("cannot load saved Native application credential")
	}
	security := &tls.Config{RootCAs: pool, Certificates: []tls.Certificate{cert}, ServerName: args[1], MinVersion: tls.VersionTLS12}
	port := u.Port()
	if port == "" {
		port = "443"
	}
	for _, p := range []string{port, "7444"} {
		address := net.JoinHostPort(host, p)
		fmt.Printf("Checking Native TLS at %s (expected identity: %s)...\n", address, args[1])
		portSecurity := security.Clone()
		if p == "7444" {
			portSecurity.NextProtos = []string{"h2"}
		}
		dialer := tls.Dialer{NetDialer: &net.Dialer{Timeout: 8 * time.Second}, Config: portSecurity}
		connection, err := dialer.DialContext(ctx, "tcp", address)
		if err != nil {
			return fmt.Errorf("cannot establish verified TLS to %s: %v", address, err)
		}
		connection.Close()
	}
	transport := &http.Transport{TLSClientConfig: security, DialContext: (&net.Dialer{Timeout: 8 * time.Second}).DialContext}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, Timeout: 10 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	u.Path = "/controller/v1/storage-sources/recovery"
	u.RawQuery, u.Fragment = "", ""
	request, _ := http.NewRequestWithContext(ctx, "GET", u.String(), nil)
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("Native authenticated request failed: %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != 200 {
		return fmt.Errorf("Native rejected the saved application credential or recovery request (HTTP %d)", response.StatusCode)
	}
	return nil
}

func fail(message string) {
	fmt.Fprintln(os.Stderr, "secret launcher: "+message)
	os.Exit(1)
}
