package tray

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"path/filepath"
)

// iconFile makes sure that dir holds i as an .ico file, which is how Windows
// loads it, and returns the path. A file with other content, for example one
// that was cut short, is replaced as a whole. dir must belong to this person.
func iconFile(dir string, i Icon) (string, error) {
	path, want := filepath.Join(dir, fmt.Sprintf("filearr-tray-%d.ico", i)), i.ICO()
	if have, err := os.ReadFile(path); err == nil && bytes.Equal(have, want) {
		return path, nil
	}
	f, err := os.CreateTemp(dir, "filearr-tray-*.tmp")
	if err != nil {
		return "", err
	}
	_, err = f.Write(want)
	if err = errors.Join(err, f.Close()); err == nil {
		err = os.Rename(f.Name(), path)
	}
	if err != nil {
		_ = os.Remove(f.Name())
		return "", err
	}
	return path, nil
}
