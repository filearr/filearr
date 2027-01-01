package tray

import "strings"

const (
	// StopEventFlag is the flag of the tray command that names its stop event.
	StopEventFlag = "stop-event"
	// StopEventPrefix and 32 random hex digits are the name of the Windows
	// event with which the service asks one tray to end.
	StopEventPrefix = `Global\filearr-agent-tray-stop-`
)

// ValidStopEvent reports whether name has exactly the form the service uses.
func ValidStopEvent(name string) bool {
	digits, ok := strings.CutPrefix(name, StopEventPrefix)
	return ok && len(digits) == 32 && strings.Trim(digits, "0123456789abcdef") == ""
}
