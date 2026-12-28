// Package fsid tells which file on disk a name stands for. Two names with the same
// (dev, inode) are hard links to one file.
package fsid

// Identity uses the field names and the signed form of central's columns: a number
// above 2^63 wraps, which keeps equal numbers equal.
type Identity struct {
	Nlink int64 `json:"nlink"`
	Inode int64 `json:"inode"`
	Dev   int64 `json:"dev"`
}
