//go:build windows

package tray

import (
	"context"

	"golang.org/x/sys/windows"
)

// WithStopEvent returns a context that also ends when the service sets the
// event called name. Without a name, or when the event cannot be opened, it
// ends only with ctx: the service can still end the tray by force. One
// goroutine waits until the event is set or the process ends.
func WithStopEvent(ctx context.Context, name string) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithCancel(ctx)
	if name == "" {
		return ctx, cancel
	}
	name16, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return ctx, cancel
	}
	event, err := windows.OpenEvent(windows.SYNCHRONIZE, false, name16)
	if err != nil {
		return ctx, cancel
	}
	go func() {
		defer windows.CloseHandle(event)
		if got, err := windows.WaitForSingleObject(event, windows.INFINITE); err == nil && got == windows.WAIT_OBJECT_0 {
			cancel()
		}
	}()
	return ctx, cancel
}
