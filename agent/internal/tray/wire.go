// Package tray is the Windows tray icon: what the service tells it and how it
// shows that.
package tray

import "time"

// Status is what the service reports to one signed-in person. The tray draws
// only this. It never holds a token, a path other than the scanned folder, or
// the text of an error.
type Status struct {
	Host        string
	LastContact time.Time          // newest success on any channel; zero: none since the service started
	Channels    map[string]Channel // "policy", "commands", "replication"; absent: not tried yet

	Maintenance, Suspended, Paused, ScanRunning bool

	ScanRoot string // only while a scan is running and has reported
	ScanSeen int

	LastScanEnd    time.Time
	LastScanResult string // "finished", "stopped", "failed"; "": never

	// Zero and false: no schedule. The time stands even while scanning is
	// paused or suspended: it is when a scan would start.
	NextScan    time.Time
	OnStartOnly bool

	Refused map[string]string // action -> code from localapi.Decide, for this caller
}

// Channel is one of the agent's connections to the server.
type Channel struct {
	Failures     int       // in a row
	FailingSince time.Time // first failure of this row; zero while Failures is 0
	Class        string    // "", unreachable, timeout, overloaded, maintenance, auth, error
}

// Exit codes of the tray for the service that started it.
const (
	ExitOK     = 0
	ExitHidden = 10 // "Hide until next sign-in": do not start it again
)
