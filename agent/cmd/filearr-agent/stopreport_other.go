//go:build !windows

package main

import "time"

// reportStopping is only needed by the service manager of Windows.
func reportStopping(uint32, time.Duration) {}
