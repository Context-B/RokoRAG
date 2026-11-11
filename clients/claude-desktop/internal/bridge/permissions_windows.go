package bridge

import (
	"fmt"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"syscall"
)

// protectDirectory limits capture access to the current Windows user because
// raw diagnostic logs can contain credentials and retrieved document contents.
func protectDirectory(path string) error {
	current, e := user.Current()
	if e != nil {
		return e
	}
	command := exec.Command(filepath.Join(os.Getenv("SystemRoot"), "System32", "icacls.exe"), path, "/inheritance:r", "/grant:r", "*"+current.Uid+":(OI)(CI)F")
	command.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	if e := command.Run(); e != nil {
		return fmt.Errorf("cannot restrict capture directory permissions: %w", e)
	}
	return nil
}
