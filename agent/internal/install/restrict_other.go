//go:build !windows

package install

import "os"

// RestrictDir creates dir if needed, readable by its owner only. The mode of an
// existing folder is left to whoever set it up.
func RestrictDir(dir string) error { return os.MkdirAll(dir, 0o700) }
