// Test-only Native stand-in: real TLS, client certificates, HTTP/2 and gRPC framing.
package main

import (
	"crypto/tls"
	"crypto/x509"
	"io"
	"net/http"
	"os"
)

func main() {
	roots := x509.NewCertPool()
	pem, _ := os.ReadFile("/fixture/root.pem")
	roots.AppendCertsFromPEM(pem)
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/rokorag.native.v1.Audit/Submit" {
			body, _ := io.ReadAll(io.LimitReader(r.Body, 4096))
			if r.ProtoMajor != 2 || len(body) < 43 || body[5] != 10 || body[6] != 36 {
				w.WriteHeader(400)
				return
			}
			w.Header().Set("Content-Type", "application/grpc")
			w.Header().Set("Trailer", "Grpc-Status, Grpc-Message")
			status := os.Getenv("AUDIT_STATUS")
			if status == "" {
				status = "0"
			}
			if status == "0" {
				w.Write(append([]byte{0, 0, 0, 0, 38, 10, 36}, body[7:43]...))
			} else {
				w.WriteHeader(200)
			}
			w.Header().Set("Grpc-Status", status)
			if status == "14" {
				w.Header().Set("Grpc-Message", "Windows audit recording could not be confirmed.")
			}
			return
		}
		if r.URL.Path == "/grpc.health.v1.Health/Check" {
			if r.ProtoMajor != 2 || r.URL.Scheme == "http" {
				w.WriteHeader(400)
				return
			}
			w.Header().Set("Content-Type", "application/grpc")
			w.Header().Set("Trailer", "Grpc-Status")
			w.Write([]byte{0, 0, 0, 0, 2, 8, 1})
			w.Header().Set("Grpc-Status", "0")
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(`{"active":true}`))
	})
	serve := func(address string) {
		server := &http.Server{Addr: address, Handler: handler, TLSConfig: &tls.Config{
			MinVersion: tls.VersionTLS12, ClientAuth: tls.RequireAndVerifyClientCert, ClientCAs: roots,
		}}
		if err := server.ListenAndServeTLS("/fixture/server.pem", "/fixture/server-key.pem"); err != nil {
			panic(err)
		}
	}
	go serve(":7444")
	serve(":7446")
}
