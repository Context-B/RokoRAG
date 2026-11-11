//go:build !windows

package personalauth

import "errors"
import "context"

func lockCredentials(context.Context, string) (func(), error) {
	return nil, errors.New("Personal desktop authorization currently requires Windows")
}

func protect([]byte) ([]byte, error) {
	return nil, errors.New("Personal desktop authorization currently requires Windows")
}
func unprotect([]byte) ([]byte, error) {
	return nil, errors.New("Personal desktop authorization currently requires Windows")
}
func replace(string, string) error {
	return errors.New("Personal desktop authorization currently requires Windows")
}
func openBrowser(string) error {
	return errors.New("Personal desktop authorization currently requires Windows")
}
