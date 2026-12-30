package main

import (
	"os"
	"path/filepath"
	"testing"
)

// Every reader of scan.json accepts the byte-order mark that Windows
// PowerShell 5 puts at the start of a "UTF-8" file.
func TestScanConfigAcceptsByteOrderMark(t *testing.T) {
	root := t.TempDir()
	write := func(t *testing.T) string {
		t.Helper()
		dir := t.TempDir()
		body := "\xef\xbb\xbf{\"roots\":[\"" + filepath.ToSlash(root) + "\"]}\r\n"
		if err := os.WriteFile(filepath.Join(dir, scanConfigName), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return dir
	}
	t.Run("start of a scan", func(t *testing.T) {
		sc, err := loadOrInitScanConfig(write(t), nil)
		if err != nil || len(sc.Roots) != 1 {
			t.Fatalf("roots=%v err=%v", sc.Roots, err)
		}
	})
	t.Run("plain read", func(t *testing.T) {
		sc, err := readScanConfig(write(t))
		if err != nil || len(sc.Roots) != 1 {
			t.Fatalf("roots=%v err=%v", sc.Roots, err)
		}
	})
	t.Run("roots from central", func(t *testing.T) {
		if _, err := setCentralScanRoots(write(t), []string{root}); err != nil {
			t.Fatal(err)
		}
	})
}
