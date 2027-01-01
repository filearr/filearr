//go:build windows

package main

import (
	"context"

	"github.com/filearr/filearr/agent/internal/tray"
)

// serviceAccount is SYSTEM, which the service runs as and so owns its pipe.
const serviceAccount = "S-1-5-18"

func runTray(ctx context.Context) (int, error) {
	return tray.Run(ctx, tray.NewClient(tray.PipeName, serviceAccount))
}
