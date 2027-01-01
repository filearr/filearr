package main

// The Windows tray icon: the command that shows it, and the status the service
// reports to it.

import (
	"context"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"time"

	cli "github.com/urfave/cli/v3"

	"github.com/filearr/filearr/agent/internal/jsonfile"
	"github.com/filearr/filearr/agent/internal/localapi"
	"github.com/filearr/filearr/agent/internal/tray"
)

// scanSilence is how long a scan may go without a sign of life before the
// status stops calling it running. A killed scan leaves "running" in its files
// until endLeftoverScans runs.
const scanSilence = 10 * time.Minute

// trayActions are the actions the tray's menu offers.
var trayActions = []localapi.Action{
	localapi.ActionPause, localapi.ActionResume, localapi.ActionScan, localapi.ActionInventory, localapi.ActionPage,
}

// trayCommand shows the icon in the session it runs in. The service starts it,
// so the help does not list it. It leaves out setupRuntime: the person it runs
// as may have no access to the agent's folder and log. run gets the name of the
// event that ends the tray, or "", and returns the exit code.
func trayCommand(run func(context.Context, string) (int, error)) *cli.Command {
	return &cli.Command{
		Name:            "tray",
		Usage:           "Show the tray icon (started by the service)",
		Hidden:          true,
		HideHelpCommand: true,
		Flags: []cli.Flag{
			&cli.StringFlag{Name: tray.StopEventFlag, Usage: "Windows event that ends the tray (set by the service)"},
		},
		Action: func(ctx context.Context, cmd *cli.Command) error {
			stopEvent := cmd.String(tray.StopEventFlag)
			if cmd.IsSet(tray.StopEventFlag) && !tray.ValidStopEvent(stopEvent) {
				return fmt.Errorf("tray: -%s: not an event of the service", tray.StopEventFlag)
			}
			code, err := run(ctx, stopEvent)
			if err != nil {
				return fmt.Errorf("tray: %w", err)
			}
			if code != tray.ExitOK {
				return cli.Exit("", code)
			}
			return nil
		},
	}
}

// trayStatus reports the live state to one caller. Each signed-in session asks
// every 10 seconds, so it reads a few small files and nothing else. A file that
// is missing or broken counts as empty.
func trayStatus(dataDir string, ops *opState, pv localapi.PolicyView, who localapi.Caller, now time.Time) tray.Status {
	var st tray.Status
	st.Host, _ = os.Hostname()
	st.LastContact, st.Channels = syncStatus.contact()
	if ops != nil {
		st.Maintenance = ops.CentralMaintenance()
	}
	scan := readScanReport(dataDir, now)
	// Looking for the folders could take longer than the icon waits.
	state := actionState(scan, ops, noFolders(dataDir, false))
	st.Suspended, st.Paused, st.ScanRunning = state.CentralSuspended, state.LocalPaused, state.ScanRunning
	st.ScanRoot, st.ScanSeen = scan.root, scan.seen
	st.LastScanEnd, st.LastScanResult = lastScan(scan.roots)

	// The scheduler already logs a bad schedule; do not repeat it per request.
	spec := resolveScanSchedule(dataDir, os.Getenv, slog.New(slog.DiscardHandler))
	st.NextScan = spec.next(now, schedBase.Load())
	st.OnStartOnly = spec.onStart && st.NextScan.IsZero()

	st.Refused = map[string]string{}
	for _, a := range trayActions {
		if ref := localapi.Decide(pv, who, a, state); ref != nil {
			st.Refused[string(a)] = ref.Code
		}
	}
	return st
}

// scanReport is what is known about scans on this machine, whoever started them.
type scanReport struct {
	running bool
	root    string // "" while nothing was reported yet
	seen    int
	roots   map[string]rootScanStat
}

func readScanReport(dataDir string, now time.Time) scanReport {
	var r scanReport
	readStateFile(dataDir, scanRootsFile, &r.roots)
	r.running, r.root, r.seen = reportedScan(dataDir, r.roots, now)
	// A scan this process started is running even before its first report.
	r.running = r.running || scanInFlight.Load()
	return r
}

// reportedScan finds the scan that is running according to the files every scan
// process writes, also one started on the command line. Progress is in
// scan-status.json; a root that has just started is only in scan-roots.json.
func reportedScan(dataDir string, roots map[string]rootScanStat, now time.Time) (running bool, root string, seen int) {
	var newest time.Time
	alive := func(stamp string) bool {
		t, err := time.Parse(time.RFC3339, stamp)
		if err != nil || now.Sub(t).Abs() >= scanSilence || !t.After(newest) {
			return false
		}
		newest = t
		return true
	}
	var progress scanStatus
	readStateFile(dataDir, scanStatusFile, &progress)
	if progress.Running && alive(progress.UpdatedAt) {
		running, root, seen = true, progress.Root, progress.Seen
	}
	for path, r := range roots {
		if r.Status == "running" && alive(r.StartedAt) {
			running, root, seen = true, path, 0
		}
	}
	return running, root, seen
}

// lastScan is the end and the result of the scan that ended last, of any root.
// When several ended in the same second, the worst result counts. The result is
// "" when that folder is being scanned again, which keeps only the time.
func lastScan(roots map[string]rootScanStat) (end time.Time, result string) {
	badness := map[string]int{"finished": 1, "stopped": 2, "failed": 3}
	for _, r := range roots {
		t, err := time.Parse(time.RFC3339, r.FinishedAt)
		if err != nil {
			continue
		}
		if t.After(end) || t.Equal(end) && badness[r.Status] > badness[result] {
			end, result = t, r.Status
		}
	}
	if result == "running" {
		result = ""
	}
	return end, result
}

// readStateFile reads one of the scan's JSON files into v, which keeps its zero
// value when the file is missing or not valid JSON.
func readStateFile(dataDir, name string, v any) {
	if b, err := os.ReadFile(filepath.Join(dataDir, name)); err == nil {
		_ = jsonfile.Unmarshal(b, v)
	}
}
