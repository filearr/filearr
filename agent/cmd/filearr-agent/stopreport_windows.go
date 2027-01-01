//go:build windows

package main

import (
	"time"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/svc"
)

// reportStopping tells Windows that the service is still stopping and for how
// long at most. The service wrapper says "stopping" only once and without a
// time, after which Windows may call the service hung. step must rise with every
// call. Call it only while the service is being stopped.
func reportStopping(step uint32, left time.Duration) {
	service := svc.StatusHandle()
	if service == 0 { // not run by the service manager
		return
	}
	// If it fails, the service only looks slow.
	_ = windows.SetServiceStatus(service, &windows.SERVICE_STATUS{
		ServiceType:  windows.SERVICE_WIN32_OWN_PROCESS,
		CurrentState: windows.SERVICE_STOP_PENDING,
		CheckPoint:   step,
		// Some more, for what the service does after the icons are gone.
		WaitHint: uint32((left + 5*time.Second).Milliseconds()),
	})
}
