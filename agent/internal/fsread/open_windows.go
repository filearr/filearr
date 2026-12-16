// Package fsread opens catalogued files for reading without getting in the way
// of the programs that own them.
package fsread

import (
	"os"

	"golang.org/x/sys/windows"
)

// Open opens path for reading and lets others delete or rename it meanwhile.
// os.Open does not: while the agent hashes a large file, its owner would get
// "the file is in use by another program".
func Open(path string) (*os.File, error) {
	name, err := windows.UTF16PtrFromString(path)
	if err != nil {
		return nil, &os.PathError{Op: "open", Path: path, Err: err}
	}
	h, err := windows.CreateFile(name, windows.GENERIC_READ,
		windows.FILE_SHARE_READ|windows.FILE_SHARE_WRITE|windows.FILE_SHARE_DELETE,
		nil, windows.OPEN_EXISTING, windows.FILE_ATTRIBUTE_NORMAL, 0)
	if err != nil {
		// os.Open knows more path forms (very long ones, for example) and words
		// the error the way callers expect.
		return os.Open(path)
	}
	return os.NewFile(uintptr(h), path), nil
}
