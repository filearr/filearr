// Package atomicfile puts a finished file in the place of another one.
package atomicfile

import (
	"os"
	"time"
)

const (
	maxTries = 10
	pause    = 50 * time.Millisecond
)

// Replace moves from to to and replaces what is there. Windows refuses that
// while anyone has the old file open, for example to read it. So it tries again
// for up to half a second.
func Replace(from, to string) error {
	return replace(func() error { return os.Rename(from, to) }, busy, time.Sleep)
}

func replace(move func() error, busy func(error) bool, sleep func(time.Duration)) error {
	for try := 1; ; try++ {
		err := move()
		if err == nil || !busy(err) || try == maxTries {
			return err
		}
		sleep(pause)
	}
}
