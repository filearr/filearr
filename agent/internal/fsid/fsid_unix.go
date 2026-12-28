//go:build !windows

package fsid

import (
	"io/fs"
	"math"
	"syscall"
)

// Of reads what the stat already holds; nil when it does not come from a real file.
func Of(info fs.FileInfo) *Identity {
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return nil
	}
	return &Identity{
		Nlink: min(int64(st.Nlink), math.MaxInt32),
		Inode: int64(st.Ino),
		Dev:   int64(st.Dev),
	}
}
