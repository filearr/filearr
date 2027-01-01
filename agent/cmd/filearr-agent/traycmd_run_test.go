package main

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	cli "github.com/urfave/cli/v3"
)

// runTrayCommand runs the tray command with run in its place and returns the
// exit code it asked for (-1: none), what it printed and its error.
func runTrayCommand(t *testing.T, run func(context.Context, string) (int, error), args ...string) (code int, printed string, err error) {
	t.Helper()
	code = -1
	var out bytes.Buffer
	oldExit, oldErr := cli.OsExiter, cli.ErrWriter
	cli.OsExiter, cli.ErrWriter = func(c int) { code = c }, &out
	defer func() { cli.OsExiter, cli.ErrWriter = oldExit, oldErr }()
	root := &cli.Command{Name: "filearr-agent", Writer: &out, ErrWriter: &out, Commands: []*cli.Command{trayCommand(run)}}
	err = root.Run(context.Background(), append([]string{"filearr-agent", "tray"}, args...))
	return code, out.String(), err
}

func TestTrayCommandExitCode(t *testing.T) {
	code, printed, err := runTrayCommand(t, func(context.Context, string) (int, error) { return 0, nil })
	if code != -1 || err != nil || printed != "" {
		t.Errorf("ended: code %d, error %v, printed %q", code, err, printed)
	}
	code, printed, _ = runTrayCommand(t, func(context.Context, string) (int, error) { return 10, nil })
	if code != 10 || printed != "" {
		t.Errorf("hidden: code %d, printed %q", code, printed)
	}
	code, _, err = runTrayCommand(t, func(context.Context, string) (int, error) { return 0, errors.New("no taskbar") })
	if code != -1 || err == nil || err.Error() != "tray: no taskbar" {
		t.Errorf("failed: code %d, error %v", code, err)
	}
}

// An ordinary user has no rights to the agent's folder and log.
func TestTrayCommandTouchesNoFiles(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "agent")
	t.Setenv("FILEARR_AGENT_DATA_DIR", dir)
	t.Setenv("FILEARR_AGENT_LOG_DIR", filepath.Join(dir, "logs"))
	if _, _, err := runTrayCommand(t, func(context.Context, string) (int, error) { return 0, nil }); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(dir); !os.IsNotExist(err) {
		t.Errorf("the agent's folder was made: %v", err)
	}
}

func TestTrayCommandStopEvent(t *testing.T) {
	const name = `Global\filearr-agent-tray-stop-0123456789abcdef0123456789abcdef`
	for _, tc := range []struct {
		args []string
		want string // what the tray gets; "refused": it does not run
	}{
		{nil, ""},
		{[]string{"-stop-event", name}, name},
		{[]string{"-stop-event", ""}, "refused"},
		{[]string{"-stop-event", `Global\other`}, "refused"},
		{[]string{"-stop-event", name + "0"}, "refused"},
	} {
		got := "refused"
		code, printed, err := runTrayCommand(t, func(_ context.Context, event string) (int, error) {
			got = event
			return 0, nil
		}, tc.args...)
		if got != tc.want || code != -1 || printed != "" || (err != nil) != (tc.want == "refused") {
			t.Errorf("%q: event %q, code %d, printed %q, error %v; want %q", tc.args, got, code, printed, err, tc.want)
		}
	}
}
