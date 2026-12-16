package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/filearr/filearr/agent/internal/filelock"
)

func TestScanRefusesToRunBesideAnother(t *testing.T) {
	data, root := t.TempDir(), t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "a.txt"), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	lock, err := filelock.TryAcquire(filepath.Join(data, scanLockName))
	if err != nil {
		t.Fatal(err)
	}
	args := []string{"-data", data, "-root", root}
	if err := runScan(args); !errors.Is(err, errScanRunning) {
		t.Fatalf("err = %v, want errScanRunning", err)
	}
	lock.Release()
	if err := runScan(args); err != nil {
		t.Fatalf("after the other scan ended: %v", err)
	}
	if err := runScan(args); err != nil {
		t.Fatalf("the lock was not given back: %v", err)
	}
}

func TestRescanWaitsForTheRunningScan(t *testing.T) {
	calls := 0
	rescanWhenFree(context.Background(), func() error {
		if calls++; calls < 3 {
			return errScanRunning
		}
		return nil
	}, time.Millisecond)
	if calls != 3 {
		t.Fatalf("calls = %d, want 3", calls)
	}
}
