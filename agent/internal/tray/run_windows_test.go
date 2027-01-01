//go:build windows

package tray

import (
	"errors"
	"runtime"
	"testing"

	"golang.org/x/sys/windows"
)

func TestOneTrayPerSession(t *testing.T) {
	name := `Local\filearr-tray-test-` + randomHex(t, 8)
	release, first, err := claimSession(name)
	if err != nil || !first {
		t.Fatalf("the first claim: %v, %v", first, err)
	}
	if _, second, err := claimSession(name); err != nil || second {
		t.Errorf("a second claim: %v, %v, want false and no error", second, err)
	}
	release()
	release, again, err := claimSession(name)
	if err != nil || !again {
		t.Fatalf("after the first one ended: %v, %v", again, err)
	}
	release()
}

// The function runs, and its error comes back, whatever state COM is in.
func TestWithCOM(t *testing.T) {
	want := errors.New("from the function")
	fn := func() error { return want }
	if err := withCOM(fn); err != want {
		t.Errorf("fresh thread: %v", err)
	}
	if err := withCOM(func() error { return withCOM(fn) }); err != want {
		t.Errorf("already ready: %v", err)
	}
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	if err := windows.CoInitializeEx(0, windows.COINIT_MULTITHREADED); err != nil {
		t.Fatalf("cannot set up the other mode: %v", err)
	}
	defer windows.CoUninitialize()
	if err := withCOM(fn); err != want {
		t.Errorf("ready in another mode: %v", err)
	}
}
