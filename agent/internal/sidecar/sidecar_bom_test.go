package sidecar

import (
	"os"
	"path/filepath"
	"testing"
)

// Windows PowerShell 5 writes "UTF-8" files with a byte-order mark, and so do
// some editors. A sidecar saved that way must load like any other: when it did
// not, the install went on without a central URL or a token.
func TestLoadFileAcceptsByteOrderMark(t *testing.T) {
	path := filepath.Join(t.TempDir(), FileName)
	body := "\xef\xbb\xbf{\"central_url\":\"https://c.example\",\"enrollment_token\":\"tok\"}\r\n"
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	c, err := LoadFile(path)
	if err != nil {
		t.Fatalf("LoadFile: %v", err)
	}
	if c.CentralURL != "https://c.example" || c.EnrollmentToken != "tok" {
		t.Fatalf("got central=%q token=%q", c.CentralURL, c.EnrollmentToken)
	}
}
