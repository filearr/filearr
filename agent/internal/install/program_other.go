//go:build !windows

package install

// RestrictProgram does nothing: elsewhere the mode of the program is set when it
// is put in place.
func RestrictProgram(string) error { return nil }
