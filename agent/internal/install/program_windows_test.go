//go:build windows

package install

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/windows"

	"github.com/filearr/filearr/agent/internal/update"
)

// needElevated skips where the test cannot set owners and rights. On GitHub it
// must be able to, so that a green run proves that the test ran.
func needElevated(t *testing.T) {
	t.Helper()
	if windows.GetCurrentProcessToken().IsElevated() {
		return
	}
	if os.Getenv("GITHUB_ACTIONS") == "true" {
		t.Fatal("this test needs an elevated process")
	}
	t.Skip("this test needs an elevated process")
}

// folderFor makes a folder whose files give Users the rights.
func folderFor(t *testing.T, name, usersRights string) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), name)
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	sd, err := windows.SecurityDescriptorFromString(
		"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;" + usersRights + ";;;BU)")
	if err != nil {
		t.Fatal(err)
	}
	dacl, _, err := sd.DACL()
	if err != nil {
		t.Fatal(err)
	}
	if err := windows.SetNamedSecurityInfo(dir, windows.SE_FILE_OBJECT,
		windows.DACL_SECURITY_INFORMATION|windows.PROTECTED_DACL_SECURITY_INFORMATION, nil, nil, dacl, nil); err != nil {
		t.Fatal(err)
	}
	return dir
}

func putFile(t *testing.T, path string) {
	t.Helper()
	if err := os.WriteFile(path, []byte("program"), 0o600); err != nil {
		t.Fatal(err)
	}
}

func rightsOf(t *testing.T, path string) string {
	t.Helper()
	sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT,
		windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatal(err)
	}
	// "AI" only says which Windows function wrote the list.
	return strings.Replace(sd.String(), "D:PAI(", "D:P(", 1)
}

// An update is moved out of a folder that only SYSTEM and Administrators may
// open, and a moved file keeps its rights.
func TestRestrictProgramAfterAnUpdate(t *testing.T) {
	needElevated(t)
	downloads := filepath.Join(t.TempDir(), "updates")
	if err := RestrictDir(downloads); err != nil {
		t.Fatal(err)
	}
	staged := filepath.Join(downloads, "new.exe")
	putFile(t, staged)
	dir := folderFor(t, "program", "0x1200a9")
	program := filepath.Join(dir, "filearr-agent.exe")
	putFile(t, program)
	if got := rightsOf(t, program); !strings.Contains(got, ";BU)") {
		t.Fatalf("installed: Users have no access: %s", got)
	}

	if _, err := update.Apply(staged, program); err != nil {
		t.Fatal(err)
	}
	if got := rightsOf(t, program); strings.Contains(got, ";BU)") {
		t.Errorf("updated: Users have access already, so nothing needs repair: %s", got)
	}
	for range 2 {
		if err := RestrictProgram(program); err != nil {
			t.Fatal(err)
		}
	}
	if got := rightsOf(t, program); got != programSDDL {
		t.Errorf("rights %s, want %s", got, programSDDL)
	}
}

// The program runs as SYSTEM, so its folder must not decide who may change it.
func TestRestrictProgramInAnOpenFolder(t *testing.T) {
	needElevated(t)
	program := filepath.Join(folderFor(t, "open", "0x1301bf"), "filearr-agent.exe")
	putFile(t, program)
	if got := rightsOf(t, program); !strings.Contains(got, "0x1301bf;;;BU)") {
		t.Fatalf("Users cannot write to begin with: %s", got)
	}
	if err := RestrictProgram(program); err != nil {
		t.Fatal(err)
	}
	if got := rightsOf(t, program); got != programSDDL {
		t.Errorf("rights %s, want %s", got, programSDDL)
	}
}

func TestRestrictProgramRefusesOtherThings(t *testing.T) {
	needElevated(t)
	dir := folderFor(t, "program", "0x1200a9")
	target := filepath.Join(dir, "other.exe")
	putFile(t, target)
	before := rightsOf(t, target)
	link := filepath.Join(dir, "filearr-agent.exe")
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{link, dir, filepath.Join(dir, "missing.exe")} {
		if err := RestrictProgram(path); err == nil {
			t.Errorf("%s was accepted", path)
		}
	}
	if got := rightsOf(t, target); got != before {
		t.Errorf("the link's target changed from %s to %s", before, got)
	}
}

// scripts/manage-windows-agent.ps1 copies over the program, which keeps its old
// rights. Its function must set the same ones as RestrictProgram.
func TestManageScriptSetsTheSameRights(t *testing.T) {
	needElevated(t)
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "scripts", "manage-windows-agent.ps1"))
	if err != nil {
		t.Fatal(err)
	}
	script := strings.ReplaceAll(string(raw), "\r\n", "\n")
	_, rest, ok := strings.Cut(script, "\nfunction Set-ProgramRights")
	body, _, ended := strings.Cut(rest, "\n}\n")
	if !ok || !ended {
		t.Fatal("the script has no function Set-ProgramRights")
	}
	file := filepath.Join(t.TempDir(), "rights.ps1")
	content := "$ErrorActionPreference = 'Stop'\nfunction Set-ProgramRights" + body + "\n}\nSet-ProgramRights $args[0]\n"
	if err := os.WriteFile(file, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, shell := range []string{"powershell.exe", "pwsh.exe"} { // version 5 and 7
		t.Run(shell, func(t *testing.T) {
			if _, err := exec.LookPath(shell); err != nil {
				if shell == "powershell.exe" || os.Getenv("GITHUB_ACTIONS") == "true" {
					t.Fatal(err)
				}
				t.Skip("PowerShell 7 is not installed")
			}
			closed := filepath.Join(t.TempDir(), "updates")
			if err := RestrictDir(closed); err != nil {
				t.Fatal(err)
			}
			for name, dir := range map[string]string{
				"closed": closed, "open": folderFor(t, "open", "0x1301bf"),
			} {
				program := filepath.Join(dir, "filearr-agent.exe")
				putFile(t, program)
				cmd := exec.Command(shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", file, program)
				if out, err := cmd.CombinedOutput(); err != nil {
					t.Fatalf("%s: %v\n%s", name, err, out)
				}
				if got := rightsOf(t, program); got != programSDDL {
					t.Errorf("%s: rights %s, want %s", name, got, programSDDL)
				}
			}
		})
	}
}
