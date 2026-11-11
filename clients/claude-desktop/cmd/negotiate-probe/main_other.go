//go:build !windows

// This isolated lab requires Windows SSPI; the production proxy is cross-platform.
package main

import (
	"fmt"
	"os"
)

func main() { fmt.Fprintln(os.Stderr, "negotiate-probe requires Windows"); os.Exit(2) }
