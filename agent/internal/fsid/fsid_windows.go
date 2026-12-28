package fsid

import "io/fs"

// Of returns nil: Windows tells this only for an opened file, which would cost one
// open per file of every scan.
func Of(fs.FileInfo) *Identity { return nil }
