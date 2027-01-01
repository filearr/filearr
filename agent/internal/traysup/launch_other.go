//go:build !windows

package traysup

import "errors"

// NewLauncher fails: only Windows has the tray icon.
func NewLauncher(string) (Launcher, error) {
	return nil, errors.New("the tray icon is only available on Windows")
}
