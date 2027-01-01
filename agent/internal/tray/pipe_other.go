//go:build !windows

package tray

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
)

var errNoPipe = fmt.Errorf("the tray icon exists only on Windows: %w", errors.ErrUnsupported)

// Serve is for Windows only. Here it returns an error at once.
func Serve(context.Context, string, Backend, *slog.Logger) error { return errNoPipe }

// NewClient is for Windows only. Here every request of the client fails.
func NewClient(string, string) *Client {
	return newClient(func(context.Context) (net.Conn, error) { return nil, errNoPipe })
}
