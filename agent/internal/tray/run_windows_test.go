//go:build windows

package tray

import "testing"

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
