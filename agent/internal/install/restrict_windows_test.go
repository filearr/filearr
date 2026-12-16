//go:build windows

package install

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/windows"
)

func TestRestrictDir(t *testing.T) {
	if !windows.GetCurrentProcessToken().IsElevated() {
		t.Skip("setting the owner needs an elevated process")
	}
	dir := filepath.Join(t.TempDir(), "data")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	before := filepath.Join(dir, "before.txt")
	if err := os.WriteFile(before, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	for range 2 { // every service start repeats it
		if err := RestrictDir(dir); err != nil {
			t.Fatal(err)
		}
	}
	after := filepath.Join(dir, "after.txt")
	if err := os.WriteFile(after, []byte("x"), 0o600); err != nil {
		t.Fatalf("the service locked itself out: %v", err)
	}
	for _, p := range []string{dir, before, after} {
		sd, err := windows.GetNamedSecurityInfo(p, windows.SE_FILE_OBJECT,
			windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
		if err != nil {
			t.Fatal(err)
		}
		s := sd.String()
		// BU = Users, WD = Everyone, AU = Authenticated Users.
		for _, who := range []string{";BU)", ";WD)", ";AU)"} {
			if strings.Contains(s, who) {
				t.Errorf("%s is still open: %s", p, s)
			}
		}
		if !strings.Contains(s, ";SY)") || !strings.Contains(s, ";BA)") {
			t.Errorf("%s lost SYSTEM or Administrators: %s", p, s)
		}
	}
	if _, err := os.ReadFile(before); err != nil {
		t.Fatal(err)
	}
}
