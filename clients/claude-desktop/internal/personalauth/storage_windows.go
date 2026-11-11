package personalauth

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"runtime"
	"syscall"
	"unsafe"
)

func lockCredentials(ctx context.Context, path string) (func(), error) {
	key := sha256.Sum256([]byte(path))
	name, _ := syscall.UTF16PtrFromString("Local\\RokoRAG.OAuth." + hex.EncodeToString(key[:]))
	handle, _, err := kernel.NewProc("CreateMutexW").Call(0, 0, uintptr(unsafe.Pointer(name)))
	if handle == 0 {
		return nil, err
	}
	// Windows mutex ownership is per OS thread, not per goroutine.
	runtime.LockOSThread()
	for {
		result, _, waitErr := kernel.NewProc("WaitForSingleObject").Call(handle, 100)
		if result == 0 || result == 0x80 {
			return func() {
				kernel.NewProc("ReleaseMutex").Call(handle)
				syscall.CloseHandle(syscall.Handle(handle))
				runtime.UnlockOSThread()
			}, nil
		}
		if result != 0x102 {
			syscall.CloseHandle(syscall.Handle(handle))
			runtime.UnlockOSThread()
			return nil, waitErr
		}
		if err := ctx.Err(); err != nil {
			syscall.CloseHandle(syscall.Handle(handle))
			runtime.UnlockOSThread()
			return nil, err
		}
	}
}

type blob struct {
	Size uint32
	Data *byte
}

var crypt = syscall.NewLazyDLL("crypt32.dll")
var kernel = syscall.NewLazyDLL("kernel32.dll")

func cryptData(data []byte, name string) ([]byte, error) {
	if len(data) == 0 {
		return nil, errors.New("empty credential data")
	}
	input := blob{uint32(len(data)), &data[0]}
	var output blob
	result, _, err := crypt.NewProc(name).Call(uintptr(unsafe.Pointer(&input)), 0, 0, 0, 0, 1, uintptr(unsafe.Pointer(&output)))
	runtime.KeepAlive(data)
	if result == 0 {
		return nil, err
	}
	defer kernel.NewProc("LocalFree").Call(uintptr(unsafe.Pointer(output.Data)))
	return append([]byte(nil), unsafe.Slice(output.Data, int(output.Size))...), nil
}
func protect(data []byte) ([]byte, error)   { return cryptData(data, "CryptProtectData") }
func unprotect(data []byte) ([]byte, error) { return cryptData(data, "CryptUnprotectData") }
func replace(from, to string) error {
	a, err := syscall.UTF16PtrFromString(from)
	if err != nil {
		return err
	}
	b, err := syscall.UTF16PtrFromString(to)
	if err != nil {
		return err
	}
	result, _, err := kernel.NewProc("MoveFileExW").Call(uintptr(unsafe.Pointer(a)), uintptr(unsafe.Pointer(b)), 9)
	if result == 0 {
		return err
	}
	return nil
}
func openBrowser(address string) error {
	verb, _ := syscall.UTF16PtrFromString("open")
	target, err := syscall.UTF16PtrFromString(address)
	if err != nil {
		return err
	}
	result, _, _ := syscall.NewLazyDLL("shell32.dll").NewProc("ShellExecuteW").Call(0, uintptr(unsafe.Pointer(verb)), uintptr(unsafe.Pointer(target)), 0, 0, 1)
	if result <= 32 {
		return errors.New("Could not open the browser for RokoRAG sign-in")
	}
	return nil
}
