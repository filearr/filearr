//go:build !windows

package main

import (
	"context"
	"errors"
)

func runTray(context.Context) (int, error) {
	return 0, errors.New("the tray icon is only available on Windows")
}
