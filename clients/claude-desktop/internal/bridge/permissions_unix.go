//go:build !windows

package bridge

import "os"

// protectDirectory makes the diagnostic directory accessible only to its owner.
func protectDirectory(path string) error { return os.Chmod(path, 0700) }
