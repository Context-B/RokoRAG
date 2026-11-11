//go:build !windows

package windowsauth

import (
	"context"
	"errors"
)

func Exchange(context.Context, string, string, string) (Token, error) {
	return Token{}, errors.New("Windows authentication requires Windows")
}

func ExchangeMCP(context.Context, string) (Token, error) {
	return Token{}, errors.New("Windows authentication requires Windows")
}
