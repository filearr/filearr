//go:build windows

package atomicfile

import (
	"errors"

	"golang.org/x/sys/windows"
)

// busy reports whether err may mean that someone has the file open.
func busy(err error) bool {
	return errors.Is(err, windows.ERROR_ACCESS_DENIED) || errors.Is(err, windows.ERROR_SHARING_VIOLATION)
}
