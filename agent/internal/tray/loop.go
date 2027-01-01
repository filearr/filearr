package tray

// loop.go connects the service to what the person sees: it asks for the status,
// runs what they click and says how that went. It makes no Windows calls.

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/filearr/filearr/agent/internal/localapi"
)

const refreshEvery = 10 * time.Second

// API is the service as the loop uses it: the methods of Client.
type API interface {
	Status(ctx context.Context) (Status, error)
	Do(ctx context.Context, a localapi.Action) (string, error)
	PageLink(ctx context.Context, tab string) (string, error)
}

// UI is the visible icon with its menu. Clicks gives the ID of the clicked
// Item. Show is called from one goroutine only.
type UI interface {
	Show(Menu)
	Clicks() <-chan string
}

// Loop runs the tray until ctx ends (ExitOK) or the person hides the icon
// (ExitHidden). open shows a link in the browser; it gets only links to the page
// on this PC.
func Loop(ctx context.Context, c API, ui UI, open func(url string) error) int {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	// Requests run beside the loop, so that a slow service never holds up a
	// click. At most one status request and one action run at a time.
	var (
		answers  = make(chan *Status) // nil: no answer
		notices  = make(chan string)
		status   *Status
		known    bool // a first answer, or the lack of one, is there
		asking   bool
		askAgain bool // an action ended while asking, so that answer may be too old
		notice   string
		waiting  []string // clicked actions; the first one is running
	)
	ask := func() {
		asking, askAgain = true, false
		go func() {
			var answer *Status
			if st, err := c.Status(ctx); err == nil {
				answer = &st
			}
			send(ctx, answers, answer)
		}()
	}
	start := func(id string) {
		go func() { send(ctx, notices, act(ctx, c, open, id)) }()
	}
	show := func() {
		if known {
			ui.Show(Render(status, time.Now(), notice))
		}
	}

	refresh := time.NewTicker(refreshEvery)
	defer refresh.Stop()
	ask()
	ui.Show(starting())
	for {
		select {
		case <-ctx.Done():
			return ExitOK
		case <-refresh.C:
			notice = "" // the answer takes it off the menu
			if !asking {
				ask()
			}
		case status = <-answers:
			asking, known = false, true
			show()
			if askAgain {
				ask()
			}
		case id := <-ui.Clicks():
			if id == "hide" {
				return ExitHidden
			}
			if _, ok := notDone[id]; !ok {
				continue
			}
			// The same click again adds nothing.
			if n := len(waiting); n > 0 && waiting[n-1] == id {
				continue
			}
			waiting = append(waiting, id)
			if len(waiting) == 1 {
				start(id)
			}
		case notice = <-notices:
			show()
			refresh.Reset(refreshEvery) // keeps the notice for a whole interval
			if asking {
				askAgain = true
			} else {
				ask()
			}
			if waiting = waiting[1:]; len(waiting) > 0 {
				start(waiting[0])
			}
		}
	}
}

// send gives v to the loop unless that has ended.
func send[T any](ctx context.Context, to chan<- T, v T) {
	if ctx.Err() != nil {
		return
	}
	select {
	case to <- v:
	case <-ctx.Done():
	}
}

// notDone starts the notice of an action that failed. Its keys are the items
// that ask the service for something.
var notDone = map[string]string{
	"scan":      "Scan not started",
	"pause":     "Scanning not paused",
	"resume":    "Scanning not resumed",
	"inventory": "Inventory not started",
	"settings":  "Page not opened",
	"logs":      "Page not opened",
}

// act runs one clicked item and returns the notice, "" when there is nothing to
// say.
func act(ctx context.Context, c API, open func(string) error, id string) string {
	tab := ""
	switch id {
	case "settings":
		tab = "controls"
	case "logs":
		tab = "logs"
	default:
		text, err := c.Do(ctx, localapi.Action(id))
		if err != nil {
			return failure(id, err)
		}
		return text
	}
	link, err := c.PageLink(ctx, tab)
	switch {
	case err != nil:
		return failure(id, err)
	case !onThisPC(link, net.InterfaceAddrs):
		return notDone[id] + " (its address is not on this PC)"
	case open(link) != nil:
		return notDone[id] + " (the browser did not start)"
	}
	return ""
}

// failure is the notice for an action that did not happen. It never quotes err:
// its text is not written for the person and could hold a link.
func failure(id string, err error) string {
	var ref *localapi.Refusal
	if errors.As(err, &ref) {
		reason, ok := reasons[ref.Code]
		if !ok {
			reason = "the service could not do it"
		}
		return notDone[id] + " (" + reason + ")"
	}
	var ne net.Error
	if errors.Is(err, os.ErrDeadlineExceeded) || errors.As(err, &ne) && ne.Timeout() {
		return "No answer from the service yet" // it may still be doing it
	}
	return notDone[id] + " (no usable answer from the service)"
}

// onThisPC reports whether link leads to a web page on this PC: plain http to a
// loopback address or to one of the PC's own, which own lists. Names do not
// count. The link becomes part of a command line, so nothing in it may end an
// argument there.
func onThisPC(link string, own func() ([]net.Addr, error)) bool {
	u, err := url.Parse(link)
	if err != nil || u.Scheme != "http" || u.User != nil || strings.ContainsAny(link, "\" \\") {
		return false
	}
	host, err := netip.ParseAddr(u.Hostname())
	if err != nil {
		return false
	}
	host = host.WithZone("").Unmap()
	if host.IsLoopback() {
		return true
	}
	addrs, err := own()
	if err != nil {
		return false
	}
	for _, a := range addrs {
		if p, err := netip.ParsePrefix(a.String()); err == nil && p.Addr().Unmap() == host {
			return true
		}
	}
	return false
}
