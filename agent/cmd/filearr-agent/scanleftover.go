package main

// A scan that is killed, by the end of the service for example, leaves "running"
// in its state files.

import (
	"errors"
	"log/slog"
	"os"
	"path/filepath"
	"time"

	"github.com/filearr/filearr/agent/internal/filelock"
	"github.com/filearr/filearr/agent/internal/jsonfile"
)

// endLeftoverScans marks scans that were killed as stopped. It does nothing
// while a scan runs, which holds the lock. Call it only where a scan is likely
// to have died, not for every status: it takes the lock itself for a moment.
func endLeftoverScans(dataDir string, log *slog.Logger) {
	if roots, progress := leftoverScans(dataDir); roots == nil && progress == nil {
		return // the usual case needs no lock
	}
	lock, err := filelock.TryAcquire(filepath.Join(dataDir, scanLockName))
	if errors.Is(err, filelock.ErrLocked) {
		return
	}
	if err != nil {
		log.Warn("cannot tell whether a scan is still running; leaving its status as it is", "err", err)
		return
	}
	defer lock.Release()
	markLeftoversStopped(dataDir, log)
}

// markLeftoversStopped does the work of endLeftoverScans for a caller that holds
// the lock.
func markLeftoversStopped(dataDir string, log *slog.Logger) {
	roots, progress := leftoverScans(dataDir)
	if roots != nil {
		writeStateFile(dataDir, scanRootsFile, roots)
	}
	// Last, because the ends in roots come from it.
	if progress != nil {
		writeStateFile(dataDir, scanStatusFile, progress)
	}
	if roots != nil || progress != nil {
		log.Info("an earlier scan did not end by itself; it now counts as stopped")
	}
}

// leftoverScans returns the contents of scan-roots.json and scan-status.json
// with every running scan stopped at its last report. nil: nothing to change, or
// not readable.
func leftoverScans(dataDir string) (roots map[string]rootScanStat, progress *scanStatus) {
	var st scanStatus
	if readWholeStateFile(dataDir, scanStatusFile, &st) && st.Running {
		stopped := st
		stopped.Running, stopped.Status = false, "stopped"
		progress = &stopped
	}
	var all map[string]rootScanStat
	if !readWholeStateFile(dataDir, scanRootsFile, &all) {
		return nil, progress
	}
	for path, r := range all {
		if r.Status != "running" {
			continue
		}
		r.Status = "stopped"
		started, err := time.Parse(time.RFC3339, r.StartedAt)
		if err == nil {
			// Starting was its first sign of life.
			r.FinishedAt = r.StartedAt
		}
		reported, rerr := time.Parse(time.RFC3339, st.UpdatedAt)
		// A report from before the start belongs to an earlier scan.
		if err == nil && rerr == nil && st.Running && st.Root == path && !reported.Before(started) {
			r.Seen, r.New, r.Changed = st.Seen, st.New, st.Changed
			r.FinishedAt = st.UpdatedAt
			r.DurationSeconds = int64(reported.Sub(started).Seconds())
		}
		all[path] = r
		roots = all
	}
	return roots, progress
}

// readWholeStateFile is readStateFile for a caller that writes the file again.
// It reports whether v holds everything that was in it.
func readWholeStateFile(dataDir, name string, v any) bool {
	b, err := os.ReadFile(filepath.Join(dataDir, name))
	return err == nil && jsonfile.Unmarshal(b, v) == nil
}
