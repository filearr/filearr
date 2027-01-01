package main

import (
	"errors"
	"testing"
	"time"

	"github.com/filearr/filearr/agent/internal/update"
)

func TestSyncTrackerStreaksAndSnapshot(t *testing.T) {
	now := time.Date(2026, 8, 25, 12, 0, 0, 0, time.UTC)
	tr := &syncTracker{channels: map[string]*syncChannel{}, now: func() time.Time { return now }}
	tr.report("replication", nil, 0)
	snap := tr.snapshot()["replication"].(map[string]any)
	if snap["ok"] != true || snap["failures"] != 0 {
		t.Fatalf("healthy channel: %+v", snap)
	}
	now = now.Add(time.Minute)
	tr.report("replication", errors.New("Post \"https://c/x\": dial tcp: connection refused"), 30*time.Second)
	now = now.Add(10 * time.Second)
	snap = tr.snapshot()["replication"].(map[string]any)
	if snap["ok"] != false || snap["failures"] != 1 || snap["class"] != "unreachable" {
		t.Fatalf("failing channel: %+v", snap)
	}
	if snap["retry_in_s"] != 20 || snap["since_success_s"] != 70 {
		t.Fatalf("timing: %+v", snap)
	}
	tr.report("replication", nil, 0)
	if s := tr.snapshot()["replication"].(map[string]any); s["failures"] != 0 || s["ok"] != true {
		t.Fatalf("success must reset the streak: %+v", s)
	}
}

func TestSyncTrackerFailingSince(t *testing.T) {
	now := time.Date(2026, 8, 25, 12, 0, 0, 0, time.UTC)
	tr := &syncTracker{channels: map[string]*syncChannel{}, now: func() time.Time { return now }}
	down := errors.New("dial tcp: connection refused")
	check := func(step string, want time.Time) {
		t.Helper()
		if _, channels := tr.contact(); !channels["commands"].FailingSince.Equal(want) {
			t.Errorf("%s: failing since %s, want %s", step, channels["commands"].FailingSince, want)
		}
	}
	first := now
	tr.report("commands", down, time.Second)
	check("first failure", first)
	now = now.Add(time.Minute)
	tr.report("commands", down, time.Second)
	check("second failure", first)
	now = now.Add(time.Minute)
	tr.report("commands", nil, 0)
	check("success", time.Time{})
	now = now.Add(time.Minute)
	tr.report("commands", down, time.Second)
	check("next streak", now)
}

func TestClassifySyncError(t *testing.T) {
	cases := map[string]string{
		"commands poll: 503 — central: maintenance":                                                      "maintenance",
		"replication-batch: 503 Service Unavailable":                                                     "overloaded",
		"commands poll: central returned 429 Too Many Requests":                                          "overloaded",
		"commands poll: central rejected the agent bearer token (401)":                                   "auth",
		"Post \"https://c\": context deadline exceeded (Client.Timeout exceeded while awaiting headers)": "timeout",
		"dial tcp 192.0.2.5:443: connect: connection refused":                                            "unreachable",
		"lookup agents.example.com: no such host":                                                        "unreachable",
		"something odd": "error",
	}
	for msg, want := range cases {
		if got := classifySyncError(errors.New(msg)); got != want {
			t.Errorf("%q: got %q want %q", msg, got, want)
		}
	}
	if classifySyncError(nil) != "" {
		t.Fatal("nil error must classify as empty")
	}
}

func TestUpdateContact(t *testing.T) {
	cases := []struct {
		msg  string
		want update.Contact
	}{
		{"commands poll: central rejected the agent bearer token (401): no", update.ContactRefused},
		{"commands poll: central returned 422: unknown field", update.ContactRefused},
		{"tls: failed to verify certificate: x509: unknown authority", update.ContactRefused},
		{"commands poll: central returned 500: boom", update.ContactNone},
		{"commands poll: central returned 503: maintenance", update.ContactNone},
		{"dial tcp 192.0.2.5:443: connect: connection refused", update.ContactNone},
		{"context deadline exceeded", update.ContactNone},
	}
	for _, c := range cases {
		tr := &syncTracker{channels: map[string]*syncChannel{}, now: time.Now}
		if tr.updateContact() != update.ContactNone {
			t.Fatal("verdict before the first poll")
		}
		tr.report("commands", errors.New(c.msg), 0)
		if got := tr.updateContact(); got != c.want {
			t.Errorf("%q: %v, want %v", c.msg, got, c.want)
		}
		tr.report("commands", nil, 0)
		tr.report("commands", errors.New(c.msg), 0)
		if got := tr.updateContact(); got != update.ContactOK {
			t.Errorf("%q after a success: %v, want ContactOK", c.msg, got)
		}
	}
}
