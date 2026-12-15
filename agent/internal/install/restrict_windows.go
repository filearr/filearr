//go:build windows

package install

import (
	"fmt"
	"os"

	"golang.org/x/sys/windows"
)

// SYSTEM and Administrators only, inherited by everything below, nothing taken
// over from the parent folder. Owned by Administrators: an owner may always
// rewrite the permissions, so a user who created the folder first must not stay it.
const restrictedSDDL = "O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"

// RestrictDir creates dir if needed and limits it to SYSTEM and Administrators.
// %ProgramData% lets every local user read what is below it and create folders
// there: without this they could read the agent's private key and its catalogue,
// or plant an update before the service installs it.
func RestrictDir(dir string) error {
	if fi, err := os.Lstat(dir); err == nil && fi.Mode()&(os.ModeSymlink|os.ModeIrregular) != 0 {
		return fmt.Errorf("%s is a link, not a folder", dir)
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	sd, err := windows.SecurityDescriptorFromString(restrictedSDDL)
	if err != nil {
		return err
	}
	owner, _, err := sd.Owner()
	if err != nil {
		return err
	}
	dacl, _, err := sd.DACL()
	if err != nil {
		return err
	}
	return windows.SetNamedSecurityInfo(dir, windows.SE_FILE_OBJECT,
		windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION|windows.PROTECTED_DACL_SECURITY_INFORMATION,
		owner, nil, dacl, nil)
}
