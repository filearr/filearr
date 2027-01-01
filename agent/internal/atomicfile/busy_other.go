//go:build !windows

package atomicfile

// Elsewhere an open file can be replaced.
func busy(error) bool { return false }
