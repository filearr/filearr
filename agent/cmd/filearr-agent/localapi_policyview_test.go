package main

import (
	"testing"
	"time"

	agentcfg "github.com/filearr/filearr/agent/internal/config"
)

// The tray policies travel from the cached document to the view the daemon
// reads; before the first policy arrives the tray is on and only
// administrators have control.
func TestLoadPolicyViewTrayPolicies(t *testing.T) {
	cache := agentcfg.NewETagCache(t.TempDir())
	if pv := loadPolicyView(cache); !pv.TrayEnabled || pv.ControlAllUsers {
		t.Fatalf("no cached policy: %+v", pv)
	}
	err := cache.Save(agentcfg.PolicyDoc{
		Version:    1,
		Policy:     []byte(`{"tray_enabled":false,"local_control_all_users":true}`),
		VerifiedAt: time.Now(),
	})
	if err != nil {
		t.Fatal(err)
	}
	if pv := loadPolicyView(cache); pv.TrayEnabled || !pv.ControlAllUsers {
		t.Fatalf("cached policy not honoured: %+v", pv)
	}
}
