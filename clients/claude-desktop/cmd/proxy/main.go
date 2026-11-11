// Command proxy runs a local MCP server for Claude Desktop and forwards its
// requests to the RokoRAG MCP server over HTTPS.
//
// Claude launches this executable from an installed .mcpb bundle. The bundle's
// manifest supplies --url with the full RokoRAG MCP endpoint. Claude exchanges
// newline-delimited JSON-RPC with the process through stdin and stdout; the
// proxy translates that transport to HTTP POST requests and returns upstream
// JSON or SSE messages to Claude. Tool definitions and execution remain on the
// RokoRAG server.
//
// Optional local capture records startup context and protocol traffic to help
// investigate what identity information Claude supplies. The proxy does not
// treat captured OS identity as proof. On Windows it authenticates using SSPI
// through the MCP API to obtain short-lived Native bearer sessions. Tokens and proofs
// are excluded from capture. Diagnostics never go to protocol stdout.
package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"os/user"
	"path/filepath"
	"rokorag/claude-desktop/internal/bridge"
	"rokorag/claude-desktop/internal/personalauth"
	"rokorag/claude-desktop/internal/windowsauth"
	"runtime"
)

func main() {
	if e := run(); e != nil {
		fmt.Fprintln(os.Stderr, "rokorag proxy:", e)
		os.Exit(1)
	}
}
func run() error {
	endpoint := flag.String("url", "", "Full HTTPS MCP endpoint")
	authURL := flag.String("auth-url", "", "Native HTTPS /auth/windows/token endpoint (Windows only)")
	windowsAuth := flag.Bool("windows-auth", runtime.GOOS == "windows", "Authenticate the Windows user through the MCP API")
	oauth := flag.Bool("oauth", false, "Authorize Personal access through browser sign-in")
	localClient := flag.String("client", "claude", "Desktop client label for setup reporting (claude or chatgpt)")
	checkAuth := flag.Bool("check-auth", false, "Verify Native Windows authentication and exit without starting MCP")
	mode := flag.String("capture", "off", "off, redacted, or raw (includes secrets)")
	base, e := os.UserConfigDir()
	if e != nil {
		return e
	}
	dir := flag.String("log-dir", filepath.Join(base, "RokoRAG", "claude-desktop", "logs"), "Local diagnostic directory")
	flag.Parse()
	if *oauth {
		*windowsAuth = false
	}
	if flag.NArg() != 0 {
		return fmt.Errorf("unexpected arguments")
	}
	if *localClient != "claude" && *localClient != "chatgpt" {
		return fmt.Errorf("client must be claude or chatgpt")
	}
	if e := bridge.ValidateURL(*endpoint); e != nil {
		return e
	}
	if *authURL != "" {
		if runtime.GOOS != "windows" {
			return fmt.Errorf("Windows authentication requires Windows")
		}
		if e := windowsauth.ValidateEndpoint(*authURL); e != nil {
			return e
		}
	} else if *windowsAuth {
		if _, err := windowsauth.MCPEndpoint(*endpoint); err != nil {
			return err
		}
	}
	if *checkAuth && *authURL == "" && !*windowsAuth && !*oauth {
		return fmt.Errorf("check-auth requires Windows authentication")
	}
	c, e := bridge.NewCapture(*mode, *dir)
	if e != nil {
		return e
	}
	defer c.Close()
	if *mode != "off" {
		fmt.Fprintln(os.Stderr, "Capture mode:", *mode, "directory:", *dir)
	}
	identity, _ := user.Current()
	c.Record("startup", map[string]any{"args": os.Args, "environment": os.Environ(), "identity": identity})
	p, e := bridge.New(*endpoint, c)
	if e != nil {
		return e
	}
	p.LocalClient = *localClient
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	if *oauth {
		if *authURL != "" {
			return fmt.Errorf("oauth cannot be combined with auth-url")
		}
		source, err := personalauth.New(*endpoint, *localClient)
		if err != nil {
			return err
		}
		p.AccessToken, p.InvalidateToken = source.Token, source.Invalidate
		if _, err = source.Token(ctx); err != nil {
			return err
		}
		if *checkAuth {
			fmt.Fprintln(os.Stderr, "RokoRAG sign-in succeeded.")
			return nil
		}
	}
	if *authURL != "" || *windowsAuth {
		source := windowsauth.NewSource(func(ctx context.Context) (windowsauth.Token, error) {
			if *authURL == "" {
				return windowsauth.ExchangeMCP(ctx, *endpoint)
			}
			return windowsauth.Exchange(ctx, *authURL, *endpoint, "")
		})
		defer source.Invalidate()
		p.AccessToken = source.Token
		p.InvalidateToken = source.Invalidate
		if _, err := source.Token(ctx); err != nil {
			return err
		}
		if *checkAuth {
			fmt.Fprintln(os.Stderr, "Windows authentication succeeded.")
			return nil
		}
	}
	// Closing stdin unblocks the reader on an interrupt.
	go func() { <-ctx.Done(); os.Stdin.Close() }()
	return p.Run(ctx, os.Stdin, os.Stdout)
}
