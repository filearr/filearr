package fsread

import (
	"io"
	"os"
	"path/filepath"
	"testing"
)

func TestOpenLetsTheOwnerDeleteTheFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "busy.bin")
	if err := os.WriteFile(path, []byte("content"), 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if err := os.Remove(path); err != nil {
		t.Fatalf("delete while being read: %v", err)
	}
	if b, err := io.ReadAll(f); err != nil || string(b) != "content" {
		t.Fatalf("reading on after the delete: %q, %v", b, err)
	}
}
