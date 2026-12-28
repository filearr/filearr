//go:build !windows

package scan

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/filearr/filearr/agent/internal/outbox"
)

// Hard links reach central as one file with two names, also after a rename. (Python's
// json reads the numbers exactly; no float in between.)
func TestScanReportsFileIdentity(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "a.bin"), []byte("same file"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "other.bin"), []byte("another"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(root, "a.bin"), filepath.Join(root, "b.bin")); err != nil {
		t.Skip("no hard links here:", err)
	}
	st := newStore(t)
	type id struct{ Nlink, Inode, Dev *int64 }
	scanned := func() map[string]id {
		t.Helper()
		if _, err := Scan(context.Background(), st, Options{Root: root}); err != nil {
			t.Fatal(err)
		}
		ob := outbox.New(st.DB())
		rows, err := ob.Unsent(context.Background(), 100)
		if err != nil {
			t.Fatal(err)
		}
		out := map[string]id{}
		for _, r := range rows {
			var e struct {
				RelPath   string `json:"rel_path"`
				EventType string `json:"event_type"`
				id
			}
			if err := json.Unmarshal([]byte(r.Payload), &e); err != nil {
				t.Fatal(err)
			}
			out[e.EventType+" "+e.RelPath] = e.id
			if _, err := ob.MarkSent(context.Background(), r.SeqNo, r.SeqNo, "t"); err != nil {
				t.Fatal(err)
			}
		}
		return out
	}
	got := scanned()
	a, b, other := got["created a.bin"], got["created b.bin"], got["created other.bin"]
	if a.Inode == nil || b.Inode == nil || other.Inode == nil {
		t.Fatalf("no identity: %v", got)
	}
	if *a.Inode != *b.Inode || *a.Dev != *b.Dev || *a.Nlink != 2 {
		t.Errorf("links differ: %v", got)
	}
	if *other.Inode == *a.Inode || *other.Nlink != 1 {
		t.Errorf("another file looks linked: %v", got)
	}

	if err := os.Rename(filepath.Join(root, "other.bin"), filepath.Join(root, "new.bin")); err != nil {
		t.Fatal(err)
	}
	moved := scanned()["moved new.bin"]
	if moved.Inode == nil || *moved.Inode != *other.Inode {
		t.Errorf("identity lost in the rename: %v", moved)
	}
	if err := os.Remove(filepath.Join(root, "new.bin")); err != nil {
		t.Fatal(err)
	}
	if gone, ok := scanned()["deleted new.bin"]; !ok || gone.Inode != nil {
		t.Errorf("deleted: %v %v", ok, gone)
	}
}
