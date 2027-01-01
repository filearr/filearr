package tray

import (
	"strings"
	"testing"
)

func TestValidStopEvent(t *testing.T) {
	const good = `Global\filearr-agent-tray-stop-0123456789abcdef0123456789abcdef`
	if !ValidStopEvent(good) {
		t.Errorf("%q is refused", good)
	}
	for _, name := range []string{
		"", StopEventPrefix, good[:len(good)-1], good + "0", " " + good, good + "\x00", good + "\n",
		strings.Replace(good, "abcdef", "ABCDEF", 1), strings.Replace(good, "abc", "gbc", 1),
		strings.Replace(good, "Global", "Local", 1), strings.TrimPrefix(good, `Global\`),
		StopEventPrefix + `..\..\0123456789abcdef01234567ab`,
	} {
		if ValidStopEvent(name) {
			t.Errorf("%q is accepted", name)
		}
	}
}
