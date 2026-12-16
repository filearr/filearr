//go:build !windows

// Package fsread opens catalogued files for reading without getting in the way
// of the programs that own them.
package fsread

import "os"

// Open opens path for reading.
func Open(path string) (*os.File, error) { return os.Open(path) }
