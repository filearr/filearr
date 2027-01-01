package tray

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestIconFile(t *testing.T) {
	old := time.Date(2026, 1, 2, 3, 4, 5, 0, time.UTC)
	for _, tc := range []struct {
		name    string
		before  []byte // nil: no file
		rewrite bool
	}{
		{"missing", nil, true},
		{"right", Scanning.ICO(), false},
		{"empty", []byte{}, true},
		{"cut short", Scanning.ICO()[:100], true},
		{"another icon", Paused.ICO(), true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			path, err := iconFile(dir, Scanning)
			if err != nil {
				t.Fatal(err)
			}
			if err := os.Remove(path); err != nil {
				t.Fatal(err)
			}
			if tc.before != nil {
				if err := os.WriteFile(path, tc.before, 0o600); err != nil {
					t.Fatal(err)
				}
				if err := os.Chtimes(path, old, old); err != nil {
					t.Fatal(err)
				}
			}
			again, err := iconFile(dir, Scanning)
			if err != nil || again != path || filepath.Dir(path) != dir {
				t.Fatalf("got %q, %v, want %q", again, err, path)
			}
			if got, err := os.ReadFile(path); err != nil || !bytes.Equal(got, Scanning.ICO()) {
				t.Errorf("wrong content, %d bytes, %v", len(got), err)
			}
			info, err := os.Stat(path)
			if err != nil {
				t.Fatal(err)
			}
			if rewritten := !info.ModTime().Equal(old); rewritten != tc.rewrite {
				t.Errorf("written: %v, want %v", rewritten, tc.rewrite)
			}
			if left, _ := os.ReadDir(dir); len(left) != 1 {
				t.Errorf("files left behind: %v", left)
			}
		})
	}
}

func TestIconFilesDiffer(t *testing.T) {
	dir, seen := t.TempDir(), map[string]bool{}
	for _, i := range []Icon{Normal, Scanning, Paused, Attention} {
		path, err := iconFile(dir, i)
		if err != nil || seen[path] {
			t.Errorf("icon %d: %q, %v", i, path, err)
		}
		seen[path] = true
	}
}

func TestIconFileReportsFailure(t *testing.T) {
	if _, err := iconFile(filepath.Join(t.TempDir(), "missing"), Normal); err == nil {
		t.Error("no error for a folder that does not exist")
	}
	// Something in the way that cannot be replaced: nothing may be left behind.
	dir := t.TempDir()
	path, err := iconFile(dir, Normal)
	if err != nil {
		t.Fatal(err)
	}
	_ = os.Remove(path)
	if err := os.MkdirAll(filepath.Join(path, "full"), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := iconFile(dir, Normal); err == nil {
		t.Error("no error although the file could not be replaced")
	}
	if left, _ := os.ReadDir(dir); len(left) != 1 {
		t.Errorf("files left behind: %v", left)
	}
}
