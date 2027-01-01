// Package atomicfile puts a finished file in the place of another one, and reads
// files that are replaced like that.
package atomicfile

import (
	"errors"
	"io/fs"
	"os"
	"time"
)

const (
	replaceTries = 10
	readTries    = 5
	pause        = 50 * time.Millisecond
)

// Replace moves from to to and replaces what is there. Windows refuses that
// while anyone has the old file open, for example to read it. So it tries again
// for up to half a second.
func Replace(from, to string) error {
	return retry(replaceTries, func() error { return os.Rename(from, to) }, busy, time.Sleep)
}

// ReadFile is os.ReadFile for a file whose absence means something: a failure
// must not be mistaken for it. Windows refuses to open a file while it is being
// replaced or while someone else has it for themselves. So any error but "not
// found" makes it try again, for a fifth of a second.
func ReadFile(path string) (content []byte, err error) {
	err = retry(readTries, func() error {
		content, err = os.ReadFile(path)
		return err
	}, func(err error) bool { return !errors.Is(err, fs.ErrNotExist) }, time.Sleep)
	return content, err
}

// retry calls do up to tries times, as long as again accepts its error.
func retry(tries int, do func() error, again func(error) bool, sleep func(time.Duration)) error {
	for try := 1; ; try++ {
		err := do()
		if err == nil || !again(err) || try == tries {
			return err
		}
		sleep(pause)
	}
}
