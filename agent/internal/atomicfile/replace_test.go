package atomicfile

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestTriesAgainWhileBusy(t *testing.T) {
	inUse, other := errors.New("in use"), errors.New("disk full")
	busy := func(err error) bool { return errors.Is(err, inUse) }
	for _, tc := range []struct {
		name    string
		answers []error // of each try; the last one repeats
		want    error
		tries   int
	}{
		{"free", []error{nil}, nil, 1},
		{"free after a moment", []error{inUse, inUse, nil}, nil, 3},
		{"never free", []error{inUse}, inUse, replaceTries},
		{"another error", []error{inUse, other}, other, 2},
	} {
		tries := 0
		var slept time.Duration
		err := retry(replaceTries, func() error {
			tries++
			return tc.answers[min(tries, len(tc.answers))-1]
		}, busy, func(d time.Duration) { slept += d })
		if !errors.Is(err, tc.want) || tries != tc.tries {
			t.Errorf("%s: %v after %d tries, want %v after %d", tc.name, err, tries, tc.want, tc.tries)
		}
		if slept > time.Second {
			t.Errorf("%s: waited %s", tc.name, slept)
		}
	}
}

func TestReplace(t *testing.T) {
	dir := t.TempDir()
	from, to := filepath.Join(dir, "new"), filepath.Join(dir, "state.json")
	for path, content := range map[string]string{from: "new", to: "old"} {
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	// On Windows the first tries fail while this reader has the file open.
	reader, err := os.Open(to)
	if err != nil {
		t.Fatal(err)
	}
	time.AfterFunc(50*time.Millisecond, func() { reader.Close() })
	if err := Replace(from, to); err != nil {
		t.Fatal(err)
	}
	if got, err := os.ReadFile(to); err != nil || string(got) != "new" {
		t.Errorf("%q, %v", got, err)
	}
	if err := Replace(from, to); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("nothing to move: %v", err)
	}
}

func TestReadFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.json")
	started := time.Now()
	if _, err := ReadFile(path); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("no file: %v", err)
	}
	if waited := time.Since(started); waited >= pause {
		t.Errorf("waited %s for a file that does not exist", waited)
	}
	// A folder cannot be read as a file, whoever the test runs as.
	if err := os.Mkdir(path, 0o700); err != nil {
		t.Fatal(err)
	}
	started = time.Now()
	if _, err := ReadFile(path); err == nil || errors.Is(err, os.ErrNotExist) {
		t.Errorf("a folder: %v", err)
	}
	if waited := time.Since(started); waited < (readTries-1)*pause || waited > time.Second {
		t.Errorf("gave up after %s", waited)
	}
}
