//go:build windows

package tray

import (
	"context"
	"errors"
	"fmt"
	"os"
	"runtime"
	"syscall"
	"time"
	"unsafe"

	"fyne.io/systray"
	"golang.org/x/sys/windows"
)

const (
	// sessionMutex keeps it to one tray per session: each session has its own
	// "Local\" names.
	sessionMutex = `Local\filearr-agent-tray`

	taskbarCheck = time.Second      // how often to look for a taskbar
	iconWait     = 30 * time.Second // for the taskbar to accept the icon
	quitWait     = 2 * time.Second  // for the icon to be taken away
)

var errTrayGone = errors.New("the window of the tray icon was closed")

var procFindWindow = windows.NewLazySystemDLL("user32.dll").NewProc("FindWindowW")

// systray ties the main goroutine to its thread as soon as it is imported, which
// would slow down every other command. Run gives it a thread of its own instead.
func init() { runtime.UnlockOSThread() }

// Run shows the icon in this session until ctx ends or the person hides it, and
// returns the exit code. When the session already has a tray, it ends at once
// with ExitOK. It can run only once in a process.
func Run(ctx context.Context, c API) (int, error) {
	release, first, err := claimSession(sessionMutex)
	if err != nil {
		return 0, fmt.Errorf("look for another tray icon: %w", err)
	}
	if !first {
		return ExitOK, nil
	}
	defer release()

	// At sign-in the taskbar may come up after this process. systray tries to
	// add the icon only once, so wait for the taskbar first.
	if !waitForTaskbar(ctx) {
		return ExitOK, nil
	}

	uiCtx, stop := context.WithCancelCause(ctx)
	defer stop(nil)
	ready, ended := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(ended)
		runtime.LockOSThread() // a window belongs to the thread that made it
		// The second function runs when the window goes, possibly twice. It does
		// not run when the message loop breaks, so stop once more.
		systray.Run(func() { close(ready) }, func() { stop(errTrayGone) })
		stop(errTrayGone)
	}()
	defer func() {
		systray.Quit() // takes the icon away; otherwise it stays until pointed at
		select {
		case <-ended:
		case <-time.After(quitWait):
		}
	}()

	// When something other than ctx ended the icon, the error lets the service
	// start a new tray. This happens too when a sign-out is cancelled: systray
	// has closed its window by then.
	over := func() (int, error) {
		if ctx.Err() != nil {
			return ExitOK, nil
		}
		return 0, context.Cause(uiCtx)
	}
	select {
	case <-ready:
	case <-uiCtx.Done():
		// Quit panics before systray has set itself up, which takes a moment.
		select {
		case <-ready:
		case <-ended:
		case <-time.After(quitWait):
		}
		return over()
	case <-time.After(iconWait): // systray does not report that it failed
		return 0, errors.New("the taskbar did not accept the icon")
	}
	if Loop(uiCtx, c, &trayUI{clicks: make(chan string, 8), giveUp: stop}, openInBrowser) == ExitHidden {
		return ExitHidden, nil
	}
	return over()
}

// claimSession reports whether this is the first process in the session to
// claim name. The claim ends with release or with the process.
func claimSession(name string) (release func(), first bool, err error) {
	name16, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return nil, false, err
	}
	h, err := windows.CreateMutex(nil, false, name16)
	switch {
	case err == nil:
		return func() { _ = windows.CloseHandle(h) }, true, nil
	case errors.Is(err, windows.ERROR_ALREADY_EXISTS):
		_ = windows.CloseHandle(h)
		return nil, false, nil
	case errors.Is(err, windows.ERROR_ACCESS_DENIED): // held under another account
		return nil, false, nil
	}
	return nil, false, err
}

// waitForTaskbar returns false when ctx ended first.
func waitForTaskbar(ctx context.Context) bool {
	class, err := windows.UTF16PtrFromString("Shell_TrayWnd")
	if err != nil {
		return false
	}
	for {
		if hwnd, _, _ := procFindWindow.Call(uintptr(unsafe.Pointer(class)), 0); hwnd != 0 {
			return true
		}
		select {
		case <-ctx.Done():
			return false
		case <-time.After(taskbarCheck):
		}
	}
}

// openInBrowser opens link with the program the person chose for web pages.
func openInBrowser(link string) error {
	link16, err := windows.UTF16PtrFromString(link)
	if err != nil {
		return err
	}
	open16, err := windows.UTF16PtrFromString("open")
	if err != nil {
		return err
	}
	return withCOM(func() error {
		return windows.ShellExecute(0, open16, link16, nil, nil, windows.SW_SHOWNORMAL)
	})
}

// withCOM runs fn on a thread that has COM ready: ShellExecute may hand the work
// to an extension that needs it.
func withCOM(fn func() error) error {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	var code syscall.Errno
	if err := windows.CoInitializeEx(0, windows.COINIT_APARTMENTTHREADED); err != nil && !errors.As(err, &code) {
		return err
	}
	switch uint32(code) { // an HRESULT
	case 0, uint32(windows.S_FALSE): // S_FALSE: it was ready already, and counts
		defer windows.CoUninitialize()
	case uint32(windows.RPC_E_CHANGED_MODE): // ready in another way, which will do
	default:
		return fmt.Errorf("CoInitializeEx: %#x", uint32(code))
	}
	return fn()
}

// trayUI is the UI on top of systray, whose functions may be called from any
// goroutine. Either mouse button opens the menu.
type trayUI struct {
	clicks  chan string
	giveUp  func(error) // called when the icon keeps failing
	drawing *drawing    // nil until the first Show, so nobody sees an unfinished menu
}

func (u *trayUI) Clicks() <-chan string { return u.clicks }

func (u *trayUI) Show(m Menu) {
	if u.drawing == nil {
		u.drawing = newDrawing(systrayBar{u.clicks})
	}
	if err := u.drawing.show(m); err != nil {
		u.giveUp(err)
	}
}

type systrayBar struct{ clicks chan<- string }

func (b systrayBar) entry(name string) entry {
	item := systray.AddMenuItem("", "")
	// systray drops a click that nobody is waiting for.
	go func() {
		for range item.ClickedCh {
			select {
			case b.clicks <- name:
			default:
			}
		}
	}()
	return item
}

func (systrayBar) separator()          { systray.AddSeparator() }
func (systrayBar) tooltip(text string) { systray.SetTooltip(text) }

// icon keeps the file itself: systray.SetIcon reports no failure, and uses a
// broken file again and again.
func (systrayBar) icon(i Icon) error {
	path, err := iconFile(os.TempDir(), i)
	if err != nil {
		return err
	}
	return systray.SetIconFromFilePath(path)
}
