// Package filelock is a lock between processes, held on an open file. The
// operating system drops it when the holder exits, however it exits, so a crash
// never leaves a stale lock behind.
package filelock

import (
	"errors"
	"fmt"
	"os"
)

// ErrLocked means another process (or another Lock in this one) holds the lock.
var ErrLocked = errors.New("already locked")

// Lock is a held lock.
type Lock struct{ f *os.File }

// TryAcquire takes the lock on path, creating the file if needed. It never
// waits: when somebody else holds it, the error is ErrLocked.
func TryAcquire(path string) (*Lock, error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open lock file: %w", err)
	}
	if err := tryLock(f); err != nil {
		_ = f.Close()
		return nil, err
	}
	return &Lock{f: f}, nil
}

// Release gives the lock up. The file stays: deleting it would let two
// processes lock two different files under the same name.
func (l *Lock) Release() { _ = l.f.Close() }
