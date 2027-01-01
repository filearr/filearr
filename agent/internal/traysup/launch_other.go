//go:build !windows

package traysup

import (
	"errors"
	"log/slog"
)

// NewLauncher fails: only Windows has the tray icon.
func NewLauncher(string, *slog.Logger) (Launcher, error) {
	return nil, errors.New("the tray icon is only available on Windows")
}
