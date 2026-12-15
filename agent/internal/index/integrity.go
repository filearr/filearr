package index

import (
	"database/sql"
	"errors"
	"fmt"
	"os"
	"time"

	"modernc.org/sqlite"
	sqlite3 "modernc.org/sqlite/lib"
)

// fullCheckEvery spaces out the full integrity check. It reads the whole database
// and every scan, push and CLI call opens it; in between, a cheap read still
// catches a damaged header or schema.
const fullCheckEvery = 24 * time.Hour

// ensureIntegrity runs the disposable-index guard (CLAUDE.md invariant 1). It
// opens the file, checks it, and — when SQLite reports corruption — deletes the
// database and its WAL/SHM sidecars so Open recreates it empty. Returns
// rebuilt=true in that case. Any OTHER error (the file is locked by another
// process, a scanner or a backup) is returned: the database also holds changes
// not yet sent to central, so it is never deleted on a guess. A non-existent or clean database returns false with
// no side effects. The rebuild is flagged upstream (Store.Rebuilt) so the caller
// knows a full rescan is required to repopulate the projection from the source
// of truth (the filesystem).
func ensureIntegrity(path string) (rebuilt bool, err error) {
	if _, statErr := os.Stat(path); os.IsNotExist(statErr) {
		return false, nil // fresh store; nothing to check
	}

	ok, err := probeIntegrity(path)
	if err != nil {
		return false, fmt.Errorf("check index %q: %w", path, err)
	}
	if ok && !schemaOutdated(path) {
		return false, nil
	}

	// Corrupt/unreadable OR an outdated schema version (a breaking column change
	// like W8-E's media_type -> file_category/file_group has no in-place
	// migration): delete file + sidecars and report a rebuild. The empty path is
	// recreated with the current schema by Open and a fresh walk re-classifies
	// every item against the live taxonomy.
	for _, suffix := range []string{"", "-wal", "-shm", "-journal", ".checked"} {
		if rmErr := os.Remove(path + suffix); rmErr != nil && !os.IsNotExist(rmErr) {
			return false, fmt.Errorf("remove corrupt index %q: %w", path+suffix, rmErr)
		}
	}
	return true, nil
}

// schemaOutdated reports whether an existing database was stamped by an OLDER
// schema version than the current binary (0 < user_version < schemaVersion). A
// fresh stamp (== schemaVersion) or an unreadable/unstamped file (0, or a probe
// error) is NOT treated as outdated here — corruption is already caught by
// probeIntegrity, and a 0 stamp is a fresh/legacy DB the caller recreates. This
// is what makes a breaking schema bump (W8-E) rebuild-friendly with no
// data-migration machinery.
func schemaOutdated(path string) bool {
	db, err := sql.Open("sqlite", path+"?_pragma=busy_timeout(5000)")
	if err != nil {
		return false
	}
	defer db.Close()
	var v int
	if err := db.QueryRow(`PRAGMA user_version`).Scan(&v); err != nil {
		return false
	}
	return v > 0 && v < schemaVersion
}

// checkedMarker is the file whose mtime records the last full check that passed.
func checkedMarker(path string) string { return path + ".checked" }

// probeIntegrity opens a short-lived connection and reports whether the database
// is intact. false means SQLite itself says it is corrupt; every other failure is
// an error.
func probeIntegrity(path string) (bool, error) {
	db, err := sql.Open("sqlite", path+"?_pragma=busy_timeout(5000)")
	if err != nil {
		return false, err
	}
	defer db.Close()

	var tables int
	if err := db.QueryRow(`SELECT count(*) FROM sqlite_master`).Scan(&tables); err != nil {
		return false, notCorruption(err)
	}
	marker := checkedMarker(path)
	if fi, err := os.Stat(marker); err == nil {
		if age := time.Since(fi.ModTime()); age >= 0 && age < fullCheckEvery {
			return true, nil
		}
	}
	var result string
	if err := db.QueryRow(`PRAGMA integrity_check`).Scan(&result); err != nil {
		return false, notCorruption(err)
	}
	if result != "ok" {
		return false, nil
	}
	// Best effort: without the marker the next open just checks again.
	_ = os.WriteFile(marker, nil, 0o600)
	now := time.Now()
	_ = os.Chtimes(marker, now, now)
	return true, nil
}

// notCorruption returns nil when err is SQLite reporting a damaged file, and err
// itself otherwise.
func notCorruption(err error) error {
	var se *sqlite.Error
	if errors.As(err, &se) {
		switch se.Code() & 0xff {
		case sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB:
			return nil
		}
	}
	return err
}
