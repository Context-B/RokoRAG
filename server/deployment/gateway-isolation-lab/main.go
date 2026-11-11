// Isolated experiment: no Native credentials, application data, or Docker socket.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/protobuf/types/known/wrapperspb"
)

func main() {
	if len(os.Args) < 2 {
		fatal(fmt.Errorf("use gateway or check"))
	}
	var err error
	switch os.Args[1] {
	case "gateway":
		err = gateway(os.Args[2:])
	case "check":
		err = check(os.Args[2:])
	case "ready":
		if len(os.Args) != 4 {
			err = fmt.Errorf("ready CONSOLE_CIDR INDEXER_CIDR")
			break
		}
		for i, cidr := range os.Args[2:] {
			var address string
			address, err = localAddress(cidr)
			if err != nil {
				break
			}
			client := &http.Client{Timeout: time.Second}
			var response *http.Response
			response, err = client.Get("http://" + net.JoinHostPort(address, fmt.Sprint(18081+i)) + "/who")
			if err != nil {
				break
			}
			response.Body.Close()
			if response.StatusCode != 200 {
				err = fmt.Errorf("listener not ready")
				break
			}
		}
	default:
		err = fmt.Errorf("unknown command")
	}
	if err != nil {
		fatal(err)
	}
}
func fatal(err error) { fmt.Fprintln(os.Stderr, err); os.Exit(1) }

func localAddress(cidr string) (string, error) {
	_, subnet, err := net.ParseCIDR(cidr)
	if err != nil {
		return "", err
	}
	addresses, err := net.InterfaceAddrs()
	if err != nil {
		return "", err
	}
	found := []string{}
	for _, a := range addresses {
		ip, _, err := net.ParseCIDR(a.String())
		if err == nil && ip.To4() != nil && subnet.Contains(ip) {
			found = append(found, ip.String())
		}
	}
	if len(found) != 1 {
		return "", fmt.Errorf("refusing to start: expected exactly one interface address in %s, got %v", cidr, found)
	}
	return found[0], nil
}

// A real unary gRPC method returns the role asserted by Envoy. No caller value
// is trusted by the mock Native backend. This exercises HTTP/2 and metadata.
func who(_ interface{}, ctx context.Context, dec func(interface{}) error, _ grpc.UnaryServerInterceptor) (interface{}, error) {
	request := new(wrapperspb.StringValue)
	if err := dec(request); err != nil {
		return nil, err
	}
	md, _ := metadata.FromIncomingContext(ctx)
	return wrapperspb.String(strings.Join(md.Get("x-lab-role"), ",")), nil
}

func gateway(args []string) error {
	if len(args) != 3 {
		return fmt.Errorf("gateway CONSOLE_CIDR INDEXER_CIDR bound|wildcard")
	}
	if args[2] != "bound" && args[2] != "wildcard" {
		return fmt.Errorf("invalid binding mode")
	}
	console, err := localAddress(args[0])
	if err != nil {
		return err
	}
	indexer, err := localAddress(args[1])
	if err != nil {
		return err
	}
	if console == indexer {
		return fmt.Errorf("role interfaces must be distinct")
	}
	fmt.Printf("Discovered console=%s indexer=%s mode=%s\n", console, indexer, args[2])
	backend, err := net.Listen("tcp", "127.0.0.1:19000")
	if err != nil {
		return err
	}
	server := grpc.NewServer()
	server.RegisterService(&grpc.ServiceDesc{ServiceName: "lab.Identity", HandlerType: (*interface{})(nil), Methods: []grpc.MethodDesc{{MethodName: "Who", Handler: who}}}, struct{}{})
	go server.Serve(backend)
	defer server.Stop()
	listeners := []interface{}{}
	for i, role := range []string{"console", "indexer"} {
		address := []string{console, indexer}[i]
		if args[2] == "wildcard" {
			address = "0.0.0.0"
		}
		// All values interpolated here are validated IPs or fixed constants.
		raw := fmt.Sprintf(`{
   "name":"%s", "address":{"socket_address":{"address":"%s","port_value":%d}},
   "filter_chains":[{"filters":[{"name":"envoy.filters.network.http_connection_manager","typed_config":{
    "@type":"type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
    "stat_prefix":"%s", "codec_type":"AUTO",
    "route_config":{"name":"%s", "virtual_hosts":[{"name":"lab","domains":["*"],"routes":[
     {"match":{"path":"/lab.Identity/Who"},"route":{"cluster":"mock_native"},
      "request_headers_to_add":[{"header":{"key":"x-lab-role","value":"%s"},"append_action":"OVERWRITE_IF_EXISTS_OR_ADD"}]},
     {"match":{"path":"/who"},"direct_response":{"status":200,"body":{"inline_string":"%s"}}}
    ]}]},
    "http_filters":[{"name":"envoy.filters.http.router","typed_config":{"@type":"type.googleapis.com/envoy.extensions.filters.http.router.v3.Router"}}]
   }}]}]}`, role, address, 18081+i, role, role, role, role)
		var listener interface{}
		if err := json.Unmarshal([]byte(raw), &listener); err != nil {
			return err
		}
		listeners = append(listeners, listener)
	}
	var cluster interface{}
	json.Unmarshal([]byte(`{"name":"mock_native","type":"STATIC","connect_timeout":"1s","http2_protocol_options":{},"load_assignment":{"cluster_name":"mock_native","endpoints":[{"lb_endpoints":[{"endpoint":{"address":{"socket_address":{"address":"127.0.0.1","port_value":19000}}}}]}]}}`), &cluster)
	config, err := json.Marshal(map[string]interface{}{"static_resources": map[string]interface{}{"listeners": listeners, "clusters": []interface{}{cluster}}})
	if err != nil {
		return err
	}
	if err = os.WriteFile("/tmp/lab-envoy.json", config, 0600); err != nil {
		return err
	}
	child := exec.Command("/usr/local/bin/envoy", "-c", "/tmp/lab-envoy.json", "--concurrency", "1", "--log-level", "warning")
	child.Stdout, child.Stderr = os.Stdout, os.Stderr
	if err = child.Start(); err != nil {
		return err
	}
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGINT)
	defer signal.Stop(signals)
	done := make(chan struct{})
	defer close(done)
	go func() {
		select {
		case <-signals:
			child.Process.Signal(syscall.SIGTERM)
		case <-done:
		}
	}()
	return child.Wait()
}

func check(args []string) error {
	if len(args) != 3 {
		return fmt.Errorf("check console|indexer|outsider CONSOLE_IP INDEXER_IP")
	}
	role := args[0]
	if role != "console" && role != "indexer" && role != "outsider" {
		return fmt.Errorf("invalid role")
	}
	failures := 0
	for i, ip := range args[1:] {
		if net.ParseIP(ip) == nil {
			return fmt.Errorf("invalid destination IP")
		}
		networkRole := []string{"console", "indexer"}[i]
		for j, listenerRole := range []string{"console", "indexer"} {
			target := net.JoinHostPort(ip, fmt.Sprint(18081+j))
			allowed := role == networkRole && role == listenerRole
			conn, err := net.DialTimeout("tcp", target, 2*time.Second)
			if conn != nil {
				conn.Close()
			}
			if !allowed {
				if err == nil {
					fmt.Printf("FAIL %s reached forbidden listener %s via %s\n", role, listenerRole, target)
					failures++
				} else {
					fmt.Printf("PASS %s blocked from %s via %s (%T)\n", role, listenerRole, target, err)
				}
				continue
			}
			if err != nil {
				fmt.Printf("FAIL allowed path %s: %v\n", target, err)
				failures++
				continue
			}
			httpClient := &http.Client{Timeout: 3 * time.Second, Transport: &http.Transport{Proxy: nil}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
			request, _ := http.NewRequest("GET", "http://"+target+"/who", nil)
			request.Header.Add("x-lab-role", "admin")
			request.Header.Add("x-lab-role", "indexer")
			response, err := httpClient.Do(request)
			if err != nil {
				fmt.Printf("FAIL HTTP %s: %v\n", target, err)
				failures++
			} else {
				body, _ := io.ReadAll(io.LimitReader(response.Body, 1024))
				response.Body.Close()
				if response.StatusCode != 200 || string(body) != role {
					fmt.Printf("FAIL HTTP identity got %q status %d\n", body, response.StatusCode)
					failures++
				} else {
					fmt.Printf("PASS HTTP %s including forged role headers\n", role)
				}
			}
			channel, err := grpc.NewClient(target, grpc.WithTransportCredentials(insecure.NewCredentials()))
			if err != nil {
				return err
			}
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			ctx = metadata.NewOutgoingContext(ctx, metadata.Pairs("x-lab-role", "admin", "x-lab-role", "indexer"))
			result := new(wrapperspb.StringValue)
			err = channel.Invoke(ctx, "/lab.Identity/Who", wrapperspb.String(""), result)
			cancel()
			channel.Close()
			if err != nil || result.Value != role {
				fmt.Printf("FAIL gRPC identity=%q error=%v\n", result.Value, err)
				failures++
			} else {
				fmt.Printf("PASS gRPC %s including forged duplicate role metadata\n", role)
			}
		}
	}
	if failures > 0 {
		return fmt.Errorf("FAIL: %d isolation/availability assertions failed", failures)
	}
	fmt.Printf("PASS: all assertions for %s\n", role)
	return nil
}
