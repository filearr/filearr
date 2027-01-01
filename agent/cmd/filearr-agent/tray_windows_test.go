//go:build windows

package main

import (
	"bufio"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"

	"github.com/filearr/filearr/agent/internal/install"
	"github.com/filearr/filearr/agent/internal/update"
)

const standInEnv = "FILEARR_TEST_STAND_IN_TRAY"

// TestStandInTray is the running program of the tests below when they start a
// copy of this test program. Otherwise it does nothing.
func TestStandInTray(t *testing.T) {
	if os.Getenv(standInEnv) == "" {
		return
	}
	os.Stdout.WriteString("running\n")
	time.Sleep(time.Minute) // ends by itself if a test does not get to it
}

// trayInJob is a running copy of the program in a job like the one the service
// puts every tray in.
type trayInJob struct {
	t       *testing.T
	program string
	cmd     *exec.Cmd
	job     windows.Handle
}

func startTrayInJob(t *testing.T) *trayInJob {
	t.Helper()
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	tr := &trayInJob{t: t, program: filepath.Join(t.TempDir(), "filearr-agent.exe")}
	copyProgram(t, self, tr.program)

	if tr.job, err = windows.CreateJobObject(nil, nil); err != nil {
		t.Fatal(err)
	}
	info := windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION{}
	info.BasicLimitInformation.LimitFlags = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
	if _, err := windows.SetInformationJobObject(tr.job, windows.JobObjectExtendedLimitInformation,
		uintptr(unsafe.Pointer(&info)), uint32(unsafe.Sizeof(info))); err != nil {
		t.Fatal(err)
	}

	tr.cmd = exec.Command(tr.program, "-test.run=^TestStandInTray$")
	tr.cmd.Env = append(os.Environ(), standInEnv+"=1")
	// The service does not run its trays in the program's folder either.
	tr.cmd.Dir = os.Getenv("SystemRoot")
	out, err := tr.cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := tr.cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { // before the folder is removed
		_ = tr.cmd.Process.Kill()
		_ = tr.cmd.Wait()
	})
	h, err := windows.OpenProcess(windows.PROCESS_SET_QUOTA|windows.PROCESS_TERMINATE, false, uint32(tr.cmd.Process.Pid))
	if err != nil {
		t.Fatal(err)
	}
	defer windows.CloseHandle(h)
	if err := windows.AssignProcessToJobObject(tr.job, h); err != nil {
		t.Fatal(err)
	}
	if line, _ := bufio.NewReader(out).ReadString('\n'); strings.TrimSpace(line) != "running" {
		t.Fatalf("the tray says %q", line)
	}
	return tr
}

// closeJob ends the tray the way the end of the service does.
func (tr *trayInJob) closeJob() {
	tr.t.Helper()
	if err := windows.CloseHandle(tr.job); err != nil {
		tr.t.Fatal(err)
	}
	ended := make(chan struct{})
	go func() { defer close(ended); _ = tr.cmd.Wait() }()
	closes(tr.t, "the tray", ended)
}

func copyProgram(t *testing.T, from, to string) {
	t.Helper()
	if err := (install.OSFS{}).CopyFile(from, to, 0o755); err != nil {
		t.Fatal(err)
	}
}

// removeUnused removes path, which fails while something still uses it.
func removeUnused(t *testing.T, path string) {
	t.Helper()
	if err := os.Remove(path); err != nil {
		t.Errorf("still in use: %v", err)
	}
}

func TestUpdateWithTrayRunning(t *testing.T) {
	tr := startTrayInJob(t)
	folder := filepath.Dir(tr.program)
	stage := func(content string) string {
		path := filepath.Join(t.TempDir(), "new.exe")
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	// The updater swaps the program first and ends the trays after that.
	previous, err := update.Apply(stage("version 2"), tr.program)
	if err != nil {
		t.Fatalf("with the tray running: %v", err)
	}
	if err := os.Remove(previous); err == nil {
		t.Error("the program of the running tray could be removed, so this test proves nothing")
	}
	tr.closeJob()

	if previous, err = update.Apply(stage("version 3"), tr.program); err != nil {
		t.Fatalf("after the tray ended: %v", err)
	}
	if got, err := os.ReadFile(tr.program); err != nil || string(got) != "version 3" {
		t.Errorf("the program is %.20q, %v", got, err)
	}
	removeUnused(t, previous)
	removeUnused(t, tr.program)
	if left, err := os.ReadDir(folder); err != nil || len(left) != 0 {
		t.Errorf("left behind: %v, %v", left, err)
	}
}

func TestUninstallWithTrayRunning(t *testing.T) {
	tr := startTrayInJob(t)
	if err := (install.OSFS{}).Remove(tr.program); err == nil {
		t.Fatal("the program of the running tray could be removed, so this test proves nothing")
	}
	tr.closeJob()
	parked, err := (install.OSFS{}).RemoveBinaryDeferred(tr.program)
	if err != nil || parked != "" {
		t.Errorf("parked %q, %v; want the file gone at once", parked, err)
	}
	if left, err := os.ReadDir(filepath.Dir(tr.program)); err != nil || len(left) != 0 {
		t.Errorf("left behind: %v, %v", left, err)
	}
}
