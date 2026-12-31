"""Filesystem safety checks for persistent caches that deserialize stored values."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import AbstractContextManager, closing
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

from diskcache import Cache

from host_platform import IS_WINDOWS

if TYPE_CHECKING:
    from _windows_file import _SecurityDescriptor

if TYPE_CHECKING or IS_WINDOWS:
    from _windows_file import (
        ERROR_FILE_NOT_FOUND,
        ERROR_PATH_NOT_FOUND,
        FILE_READ_ATTRIBUTES,
        GetCurrentProcess,
        win32con,
        win32file,
        win32security,
    )

    # Python's mkdir(mode=0o700) uses OWNER RIGHTS for the object's owner.
    _OWNER_RIGHTS = win32security.ConvertStringSidToSid("S-1-3-4")
    _CHILDREN = win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE

    def _check_windows_parents(directory: Path) -> None:
        # OPEN_REPARSE_POINT only applies to the final path component. Check
        # existing parents from the root down before creating any children.
        for parent in reversed(directory.parents):
            if parent == parent.parent:
                continue
            try:
                attributes = cast(int, getattr(parent.lstat(), "st_file_attributes"))
            except FileNotFoundError:
                break
            if attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Cache parent must not be a reparse point: {parent}")

    @cache
    def _trusted_owners() -> tuple[object, ...]:
        with closing(win32security.OpenProcessToken(GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
            user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        return (
            user,
            win32security.CreateWellKnownSid(win32security.WinLocalSystemSid),
            win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid),
        )

    def _directory_security(directory: Path) -> _SecurityDescriptor:
        """Read attributes and permissions from the same handle without following junctions."""
        handle = win32file.CreateFile(
            str(directory),
            win32con.READ_CONTROL | FILE_READ_ATTRIBUTES,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
            None,
            win32con.OPEN_EXISTING,
            win32file.FILE_FLAG_BACKUP_SEMANTICS | win32file.FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        with closing(handle):
            attributes = win32file.GetFileInformationByHandle(int(handle))[0]
            if attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Cache directory must not be a reparse point: {directory}")
            if not attributes & win32con.FILE_ATTRIBUTE_DIRECTORY:
                raise ValueError(f"Cache path is not a directory: {directory}")
            return win32security.GetSecurityInfo(
                int(handle),
                win32security.SE_FILE_OBJECT,
                win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
            )

    def _validate_windows_cache(directory: Path) -> None:
        """Check the owner before trusting OWNER RIGHTS, including on inherited grants."""
        try:
            security = _directory_security(directory)
        except win32security.error as exc:
            if exc.winerror not in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
                raise
            _create_cache_directory(directory)
            security = _directory_security(directory)
        trusted = _trusted_owners()
        if security.GetSecurityDescriptorOwner() not in trusted:
            raise ValueError(f"Untrusted cache directory owner: {directory}")
        acl = security.GetSecurityDescriptorDacl()
        if acl is None:
            raise ValueError(f"Cache directory has no access control list: {directory}")

        allowed = (*trusted, _OWNER_RIGHTS)
        inheritance = 0
        for index in range(acl.GetAceCount()):
            entry = acl.GetAce(index)
            kind, flags = entry[0]
            if kind == win32security.ACCESS_DENIED_ACE_TYPE:
                continue
            if kind != win32security.ACCESS_ALLOWED_ACE_TYPE:
                raise ValueError(f"Unsupported cache access rule: {directory}")
            if entry[2] not in allowed:
                raise ValueError(f"Cache directory grants access to other accounts: {directory}")
            if not flags & win32con.NO_PROPAGATE_INHERIT_ACE:
                inheritance |= flags & _CHILDREN
        if inheritance != _CHILDREN:
            raise ValueError(f"Cache permissions must extend to files and subdirectories: {directory}")


def _create_cache_directory(directory: Path) -> None:
    # Path.mkdir(parents=True) would create intermediate caches with default permissions.
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
    except FileNotFoundError:
        if directory.parent == directory:
            raise
        _create_cache_directory(directory.parent)
        directory.mkdir(mode=0o700, exist_ok=True)


def _normalise_cache_path(directory: Path) -> Path:
    # Win32 collapses '..' before looking up parents. Resolving symlinks here
    # would hide junctions and change POSIX traversal semantics.
    return Path(os.path.abspath(directory)) if IS_WINDOWS else directory


def _prepare_cache_directory(directory: Path) -> str:
    if IS_WINDOWS:
        try:
            _check_windows_parents(directory)
            _validate_windows_cache(directory)
        except win32security.error as exc:
            raise ValueError(f"Cannot verify cache directory permissions: {directory}") from exc
    else:
        try:
            mode = directory.lstat().st_mode
        except FileNotFoundError:
            _create_cache_directory(directory)
            mode = directory.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise ValueError(f"Cache directory must not be a symlink: {directory}")
        if not stat.S_ISDIR(mode):
            raise ValueError(f"Cache path is not a directory: {directory}")
        if mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError(f"Cache directory must not be group- or world-writable: {directory}")
    return str(directory)


def prepare_private_cache_directory(directory: Path | None) -> str | None:
    """Create and validate a cache directory that no other local user can write."""
    if directory is None:
        return None
    return _prepare_cache_directory(_normalise_cache_path(directory))


def prepare_disk_cache_directory(directory: Path | None) -> str | None:
    """Validate the exact path diskcache will open after expanding the user and environment."""
    if directory is None:
        return None
    expanded = os.path.expandvars(os.path.expanduser(directory))
    path = _normalise_cache_path(Path(expanded)).absolute()
    if not expanded or os.path.expandvars(os.path.expanduser(path)) != str(path):
        raise ValueError("Cache directory must expand to a single stable path.")
    return _prepare_cache_directory(path)


class DiskCache(Protocol):
    """The subset of diskcache used by the dashboard. Values need validation after loading."""

    def __contains__(self, key: object) -> bool: ...
    def get(self, key: object, *, tag: bool = False, retry: bool = False) -> object: ...
    def set(
        self, key: object, value: object, *, expire: float | None = None, tag: str | None = None, retry: bool = False,
    ) -> bool: ...
    def delete(self, key: object, *, retry: bool = False) -> bool: ...
    def pop(self, key: object, *, retry: bool = False) -> object: ...
    def expire(self) -> int: ...
    def iterkeys(self) -> Iterator[object]: ...
    def transact(self, *, retry: bool = False) -> AbstractContextManager[None]: ...
    def close(self) -> None: ...


def open_disk_cache(directory: Path | None, *, size_limit: int | None = None) -> DiskCache:
    path = prepare_disk_cache_directory(directory)
    if size_limit is None:
        return Cache(directory=path)
    return Cache(directory=path, size_limit=size_limit)
