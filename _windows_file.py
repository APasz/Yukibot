"""Windows file access, cache permissions and atomic replacement."""

import os
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

if TYPE_CHECKING:
    # pywin32 is only installed on Windows. Describe the native calls used below.
    class _Win32Error(Exception):
        @property
        def winerror(self) -> int: ...
        @property
        def strerror(self) -> str: ...

    class _AccessControlList(Protocol):
        def GetAceCount(self) -> int: ...
        def GetAce(self, index: int, /) -> tuple[tuple[int, int], int, object]: ...

    class _SecurityDescriptor(Protocol):
        def GetSecurityDescriptorOwner(self) -> object: ...
        def GetSecurityDescriptorDacl(self) -> _AccessControlList | None: ...
        def GetSecurityDescriptorControl(self) -> tuple[int, int]: ...
        def SetSecurityDescriptorControl(self, mask: int, value: int, /) -> None: ...

    class _SecurityAttributes(Protocol):
        bInheritHandle: bool
        SECURITY_DESCRIPTOR: _SecurityDescriptor

    class _SecurityAPI(Protocol):
        error: type[_Win32Error]
        DACL_SECURITY_INFORMATION: int
        OWNER_SECURITY_INFORMATION: int
        ACCESS_DENIED_ACE_TYPE: int
        ACCESS_ALLOWED_ACE_TYPE: int
        TokenUser: int
        WinLocalSystemSid: int
        WinBuiltinAdministratorsSid: int
        SE_FILE_OBJECT: int
        SDDL_REVISION_1: int

        def ConvertStringSidToSid(self, sid: str, /) -> object: ...
        def CreateWellKnownSid(self, kind: int, /) -> object: ...
        def OpenProcessToken(self, process: object, access: int, /) -> _Handle: ...
        def GetTokenInformation(self, token: _Handle, kind: int, /) -> tuple[object, int]: ...
        def SECURITY_ATTRIBUTES(self) -> _SecurityAttributes: ...
        def GetFileSecurity(self, path: str, info: int, /) -> _SecurityDescriptor: ...
        def SetFileSecurity(self, path: str, info: int, descriptor: _SecurityDescriptor, /) -> None: ...
        def GetSecurityInfo(self, handle: int, kind: int, info: int, /) -> _SecurityDescriptor: ...
        def ConvertSecurityDescriptorToStringSecurityDescriptor(
            self, descriptor: _SecurityDescriptor, revision: int, info: int, /
        ) -> str: ...
        def ConvertStringSecurityDescriptorToSecurityDescriptor(self, text: str, revision: int, /) -> _SecurityDescriptor: ...

    class _Handle(Protocol):
        def __int__(self) -> int: ...
        def close(self) -> None: ...

    class _FileAPI(Protocol):
        GENERIC_WRITE: int
        CREATE_NEW: int
        FILE_ATTRIBUTE_NORMAL: int
        FILE_FLAG_BACKUP_SEMANTICS: int
        FILE_FLAG_OPEN_REPARSE_POINT: int

        def GetFileInformationByHandle(self, handle: int, /) -> tuple[int, *tuple[object, ...]]: ...
        def CreateFile(
            self, path: str, access: int, share: int, attributes: _SecurityAttributes | None,
            disposition: int, flags: int, template: None, /
        ) -> _Handle: ...
        def WriteFile(self, handle: int, data: bytes, /) -> tuple[int, int]: ...

    class _SecurityFlags(Protocol):
        SE_DACL_PROTECTED: int
        SE_DACL_AUTO_INHERITED: int
        SE_DACL_AUTO_INHERIT_REQ: int

    class _WindowsConstants(Protocol):
        CONTAINER_INHERIT_ACE: int
        OBJECT_INHERIT_ACE: int
        NO_PROPAGATE_INHERIT_ACE: int
        FILE_ATTRIBUTE_DIRECTORY: int
        FILE_ATTRIBUTE_REPARSE_POINT: int
        FILE_SHARE_READ: int
        FILE_SHARE_WRITE: int
        OPEN_EXISTING: int
        READ_CONTROL: int
        TOKEN_QUERY: int

    win32con: _WindowsConstants
    win32file: _FileAPI
    win32security: _SecurityAPI
    winnt: _SecurityFlags
    ERROR_FILE_NOT_FOUND: int
    FILE_READ_ATTRIBUTES: int
    ERROR_PATH_NOT_FOUND: int

    def GetCurrentProcess() -> object: ...
else:
    import win32con as win32con
    import win32file
    import win32security
    import winnt
    from ntsecuritycon import FILE_READ_ATTRIBUTES as FILE_READ_ATTRIBUTES
    from win32api import GetCurrentProcess as GetCurrentProcess
    from winerror import ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND as ERROR_PATH_NOT_FOUND


def atomic_io_path(path: Path, *, force_extended: bool = False) -> Path:
    """Use the Windows extended namespace for long paths and batch identity checks."""
    absolute = os.path.abspath(path)
    if absolute.startswith(("\\\\?\\", "\\\\.\\")) or (not force_extended and len(absolute.encode("utf-16-le")) < 260 * 2):
        return path
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


@dataclass(frozen=True, slots=True)
class WindowsFilePermissions:
    """Reuse one DACL snapshot for the replacement and any rollback copy."""

    attributes: _SecurityAttributes
    expected_dacl: str
    original: _SecurityDescriptor | None

    def apply(self, temporary: Path, handle: int) -> None:
        """Restore inheritance if needed and verify the open file before writing."""
        info = win32security.DACL_SECURITY_INFORMATION
        if self.original is not None:
            win32security.SetFileSecurity(str(temporary), info, self.original)
        staged = win32security.GetSecurityInfo(handle, win32security.SE_FILE_OBJECT, info)
        if _windows_dacl(staged) != self.expected_dacl:
            raise PermissionError(f"Cannot preserve access rules for {temporary}")


def _windows_dacl(descriptor: _SecurityDescriptor) -> str:
    return win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
        descriptor, win32security.SDDL_REVISION_1, win32security.DACL_SECURITY_INFORMATION
    )


def _private_descriptor() -> _SecurityDescriptor:
    # Match Python's private directory policy for the owner, SYSTEM and Administrators.
    return win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:P(A;;FA;;;OW)(A;;FA;;;SY)(A;;FA;;;BA)", win32security.SDDL_REVISION_1
    )


def file_permissions(pointer: Path, *, private: bool = False) -> WindowsFilePermissions | None:
    if private:
        descriptor = _private_descriptor()
    else:
        try:
            descriptor = win32security.GetFileSecurity(str(pointer), win32security.DACL_SECURITY_INFORMATION)
        except win32security.error as exc:
            if exc.winerror == ERROR_FILE_NOT_FOUND:
                return None  # New ordinary files inherit from their parent.
            raise OSError(None, exc.strerror, str(pointer), exc.winerror) from exc

    attributes = win32security.SECURITY_ATTRIBUTES()
    attributes.bInheritHandle = False
    expected = _windows_dacl(descriptor)
    control, _ = descriptor.GetSecurityDescriptorControl()
    if control & winnt.SE_DACL_PROTECTED:
        attributes.SECURITY_DESCRIPTOR = descriptor
        return WindowsFilePermissions(attributes, expected, None)

    # CreateFile would merge current parent grants into an unprotected DACL.
    # Start protected, then restore the original rules before writing any data.
    attributes.SECURITY_DESCRIPTOR = _private_descriptor()
    if control & winnt.SE_DACL_AUTO_INHERITED:
        descriptor.SetSecurityDescriptorControl(winnt.SE_DACL_AUTO_INHERIT_REQ, winnt.SE_DACL_AUTO_INHERIT_REQ)
    return WindowsFilePermissions(attributes, expected, descriptor)


def stage_file_bytes(pointer: Path, contents: bytes, permissions: WindowsFilePermissions | None) -> Path:
    # The destination name may already fill the filesystem's component limit.
    temporary = atomic_io_path(pointer.with_name(f".yukibot-{uuid4().hex}.tmp"))
    try:
        handle = win32file.CreateFile(
            str(temporary),
            win32file.GENERIC_WRITE,
            0,
            permissions.attributes if permissions is not None else None,
            win32file.CREATE_NEW,
            win32file.FILE_ATTRIBUTE_NORMAL,
            None,
        )
        try:
            with closing(handle):
                if permissions is not None:
                    permissions.apply(temporary, int(handle))
                _, written = win32file.WriteFile(int(handle), contents)
                if written != len(contents):
                    raise OSError(f"Incomplete write to {temporary}")
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return temporary
    except win32security.error as exc:
        raise OSError(None, exc.strerror, str(pointer), exc.winerror) from exc
