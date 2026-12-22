"""Windows permission fixtures for isolated test files and directories."""

from pathlib import Path

import win32security


def grant_everyone(path: Path, access: int, flags: int = 0) -> None:
    """Add a grant to a disposable fixture, retaining the owner's access."""
    info = win32security.DACL_SECURITY_INFORMATION
    acl = win32security.GetFileSecurity(str(path), info).GetSecurityDescriptorDacl()
    everyone = win32security.CreateWellKnownSid(win32security.WinWorldSid)
    acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, access, everyone)
    win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, info, None, None, acl, None)


def granted_sids(path: Path) -> set[str]:
    info = win32security.DACL_SECURITY_INFORMATION
    acl = win32security.GetFileSecurity(str(path), info).GetSecurityDescriptorDacl()
    return {
        win32security.ConvertSidToStringSid(ace[2])
        for index in range(acl.GetAceCount())
        if (ace := acl.GetAce(index))[0][0] == win32security.ACCESS_ALLOWED_ACE_TYPE
    }
