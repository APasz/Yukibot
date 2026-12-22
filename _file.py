import enum
import importlib
import importlib.util
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import zipfile
from collections.abc import AsyncIterator, Callable, Collection, Mapping
from dataclasses import dataclass
from logging import Logger
from pathlib import Path
from subprocess import CompletedProcess
from threading import Event
from types import ModuleType
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import aiofiles
import hikari

import config
from _async_utils import run_blocking, run_blocking_cancellable
from archive_safety import extract_rar_entries, open_rar_archive, validated_archive_member_path, validated_rar_entries

if os.name == "nt":
    from contextlib import closing

    import win32file
    import win32security
    import winerror
    import winnt

    if TYPE_CHECKING:
        # These extension types exist only in the pywin32 stubs.
        from _win32typing import PySECURITY_ATTRIBUTES, PySECURITY_DESCRIPTOR  # pyright: ignore[reportMissingModuleSource]

log: Logger = logging.getLogger(__name__)
MOD_UPLOAD_STAGING_PREFIX = ".yukibot-mod-upload-"
_DISK_SPACE_RESERVE_BYTES = 256 * 1024**2


class InsufficientDiskSpaceError(ValueError):
    """The target filesystem cannot hold a transfer and its working files."""


def require_free_disk_space(directory: Path, required_bytes: int) -> None:
    """Keep working room beyond a transfer's declared storage requirement."""
    if required_bytes < 0:
        raise ValueError("Required disk space cannot be negative.")
    if shutil.disk_usage(directory).free < required_bytes + _DISK_SPACE_RESERVE_BYTES:
        raise InsufficientDiskSpaceError("Insufficient free disk space for the upload and its temporary files.")


@dataclass(frozen=True, slots=True)
class LogTail:
    lines: tuple[str, ...]
    truncated: bool


def read_log_tail(path: Path, *, max_lines: int, max_bytes: int | None = None) -> LogTail:
    """Read backwards in chunks, decoding only after joining split UTF-8 sequences."""
    if max_lines < 1:
        raise ValueError("Log tail line limit must be at least 1.")
    if max_bytes is not None and max_bytes < 1:
        raise ValueError("Log tail byte limit must be at least 1.")
    with path.open("rb") as handle:
        position = handle.seek(0, os.SEEK_END)
        start = max(0, position - max_bytes) if max_bytes is not None else 0
        chunks: list[bytes] = []
        newline_count = 0
        while position > start and newline_count <= max_lines:
            read_size = min(8192, position - start)
            position -= read_size
            handle.seek(position)
            chunk = handle.read(read_size)
            if not chunk:
                break
            chunks.append(chunk)
            newline_count += chunk.count(b"\n")

    # Split physical lines before decoding. JSON strings may contain Unicode line separators.
    lines = b"".join(reversed(chunks)).splitlines()
    return LogTail(
        lines=tuple(line.decode(config.STR_ENCODE, errors="replace") for line in lines[-max_lines:]),
        truncated=position > 0 or len(lines) > max_lines,
    )


def _atomic_io_path(path: Path, *, force_extended: bool = False) -> Path:
    """Use the Windows extended namespace for long paths and batch identity checks."""
    if os.name != "nt":
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith(("\\\\?\\", "\\\\.\\")) or (not force_extended and len(absolute.encode("utf-16-le")) < 260 * 2):
        return path
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


if os.name == "nt":
    @dataclass(frozen=True, slots=True)
    class _WindowsFilePermissions:
        """Reuse one DACL snapshot for the replacement and any rollback copy."""

        attributes: PySECURITY_ATTRIBUTES
        expected_dacl: str
        original: PySECURITY_DESCRIPTOR | None

        def apply(self, temporary: Path, handle: int) -> None:
            """Restore inheritance if needed and verify the open file before writing."""
            info = win32security.DACL_SECURITY_INFORMATION
            if self.original is not None:
                win32security.SetFileSecurity(str(temporary), info, self.original)
            staged = win32security.GetSecurityInfo(handle, win32security.SE_FILE_OBJECT, info)
            if _windows_dacl(staged) != self.expected_dacl:
                raise PermissionError(f"Cannot preserve access rules for {temporary}")

    def _windows_dacl(descriptor: PySECURITY_DESCRIPTOR) -> str:
        return win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
            descriptor, win32security.SDDL_REVISION_1, win32security.DACL_SECURITY_INFORMATION
        )

    def _private_descriptor() -> PySECURITY_DESCRIPTOR:
        # Match Python's private directory policy for the owner, SYSTEM and Administrators.
        return win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            "D:P(A;;FA;;;OW)(A;;FA;;;SY)(A;;FA;;;BA)", win32security.SDDL_REVISION_1
        )

    def _file_permissions(pointer: Path, *, private: bool = False) -> _WindowsFilePermissions | None:
        if private:
            descriptor = _private_descriptor()
        else:
            try:
                descriptor = win32security.GetFileSecurity(str(pointer), win32security.DACL_SECURITY_INFORMATION)
            except win32security.error as exc:
                if exc.winerror == winerror.ERROR_FILE_NOT_FOUND:
                    return None  # New ordinary files inherit from their parent.
                raise OSError(None, exc.strerror, str(pointer), exc.winerror) from exc

        attributes = win32security.SECURITY_ATTRIBUTES()
        attributes.bInheritHandle = False
        expected = _windows_dacl(descriptor)
        control, _ = descriptor.GetSecurityDescriptorControl()
        if control & winnt.SE_DACL_PROTECTED:
            attributes.SECURITY_DESCRIPTOR = descriptor
            return _WindowsFilePermissions(attributes, expected, None)

        # CreateFile would merge current parent grants into an unprotected DACL.
        # Start protected, then restore the original rules before writing any data.
        attributes.SECURITY_DESCRIPTOR = _private_descriptor()
        if control & winnt.SE_DACL_AUTO_INHERITED:
            descriptor.SetSecurityDescriptorControl(winnt.SE_DACL_AUTO_INHERIT_REQ, winnt.SE_DACL_AUTO_INHERIT_REQ)
        return _WindowsFilePermissions(attributes, expected, descriptor)

    def _stage_file_bytes(pointer: Path, contents: bytes, permissions: _WindowsFilePermissions | None) -> Path:
        # The destination name may already fill the filesystem's component limit.
        temporary = _atomic_io_path(pointer.with_name(f".yukibot-{uuid4().hex}.tmp"))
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

else:
    def _file_permissions(pointer: Path, *, private: bool = False) -> int | None:
        if private:
            return None
        try:
            return stat.S_IMODE(pointer.stat().st_mode)
        except FileNotFoundError:
            return None

    def _stage_file_bytes(pointer: Path, contents: bytes, permissions: int | None) -> Path:
        handle = tempfile.NamedTemporaryFile(prefix=".yukibot-", suffix=".tmp", dir=pointer.parent, delete=False)
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(contents)
                if permissions is not None:
                    os.fchmod(handle.fileno(), permissions)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return temporary


def atomic_write_bytes(pointer: Path, contents: bytes, *, private: bool = False) -> None:
    """Preserve existing permissions unless the caller requests private access."""
    pointer = _atomic_io_path(pointer)
    temporary = _stage_file_bytes(pointer, contents, _file_permissions(pointer, private=private))
    try:
        temporary.replace(pointer)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _atomic_destination(pointer: Path) -> Path:
    """Follow symlinks to existing or new targets without masking resolution errors."""
    return Path(os.path.realpath(_atomic_io_path(pointer), strict=os.path.ALLOW_MISSING))


def atomic_write_files(contents: Mapping[Path, bytes]) -> None:
    """Stage related small files and roll back replacements if a later replacement fails."""
    if len(contents) == 1:
        pointer, data = next(iter(contents.items()))
        atomic_write_bytes(_atomic_destination(pointer), data)
        return

    destinations: dict[Path, tuple[Path, bytes]] = {}
    for pointer, data in contents.items():
        destination = _atomic_destination(pointer)
        # Windows realpath retains an explicit extended prefix even for short paths.
        key = _atomic_io_path(destination, force_extended=True)
        if key in destinations:
            raise ValueError(f"Multiple writes target the same file: {pointer}")
        destinations[key] = (destination, data)

    staged: dict[Path, Path] = {}
    backups: dict[Path, Path] = {}
    replaced: list[Path] = []
    try:
        for pointer, data in destinations.values():
            permissions = _file_permissions(pointer)
            if permissions is not None:
                backups[pointer] = _stage_file_bytes(pointer, pointer.read_bytes(), permissions)
            staged[pointer] = _stage_file_bytes(pointer, data, permissions)
        try:
            for pointer, _ in destinations.values():
                staged[pointer].replace(pointer)
                del staged[pointer]
                replaced.append(pointer)
        except BaseException as error:
            errors: list[BaseException] = [error]
            for pointer in reversed(replaced):
                backup = backups.pop(pointer, None)
                try:
                    if backup is None:
                        pointer.unlink()
                    else:
                        backup.replace(pointer)
                except OSError as rollback_error:
                    if backup is not None:
                        rollback_error.add_note(f"Original contents retained at {backup}.")
                    log.error("File rollback failed: file=%s recovery_copy=%s", pointer, backup)
                    errors.append(rollback_error)
            if len(errors) > 1:
                raise BaseExceptionGroup("File replacement and rollback failed", errors) from None
            if replaced:
                failed_pointer = next(iter(staged), None)
                log.warning("File update rolled back: restored_files=%s failed_file=%s", len(replaced), failed_pointer)
            raise
    finally:
        for temporary in (*staged.values(), *backups.values()):
            temporary.unlink(missing_ok=True)


class ArchiveKind(enum.StrEnum):
    ZIP = "zip"
    SEVEN_ZIP = "7z"
    RAR = "rar"


class File_Utils:
    @staticmethod
    def _detect_archive_kind(archive_path: Path) -> ArchiveKind:
        if zipfile.is_zipfile(archive_path):
            return ArchiveKind.ZIP
        for kind in (ArchiveKind.SEVEN_ZIP, ArchiveKind.RAR):
            if archive_path.suffix.casefold() == f".{kind.value}":
                return kind
        raise ValueError(f"Unsupported archive type: {archive_path.name}")

    @staticmethod
    def _normalise_archive_member_path(member_name: str) -> Path:
        """Interpret Windows ZIP separators before applying path safety checks."""
        path = validated_archive_member_path(member_name.replace("\\", "/"), archive_label="Archive")
        return Path(*path.parts)

    @classmethod
    def _extract_zip_archive(cls, archive_path: Path, staging_dir: Path) -> None:
        with zipfile.ZipFile(archive_path, "r") as archive:
            for member in archive.infolist():
                member_name: str = member.filename
                if not member_name:
                    continue
                relative_path: Path = cls._normalise_archive_member_path(member_name)
                target_path: Path = staging_dir / relative_path
                try:
                    if member_name.endswith(("/", "\\")):
                        target_path.mkdir(parents=True, exist_ok=True)
                        continue
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member, "r") as source, target_path.open("xb") as target:
                        shutil.copyfileobj(source, target)
                except (FileExistsError, NotADirectoryError, IsADirectoryError, PermissionError) as xcp:
                    # Windows reports access denied when a file entry collides with a directory.
                    if isinstance(xcp, PermissionError) and not target_path.is_dir():
                        raise
                    raise ValueError(f"Archive members have conflicting paths: {relative_path}") from xcp

    @staticmethod
    def _extract_7z_archive(archive_path: Path, staging_dir: Path) -> None:
        if importlib.util.find_spec("py7zr") is not None:
            py7zr_module: ModuleType = importlib.import_module("py7zr")
            seven_zip_file_cls = getattr(py7zr_module, "SevenZipFile")
            with seven_zip_file_cls(archive_path, mode="r") as archive:
                archive.extractall(path=staging_dir)
            return

        for executable_name in ("7zz", "7z", "7za"):
            executable: str | None = shutil.which(executable_name)
            if executable is None:
                continue
            result: CompletedProcess[str] = subprocess.run(
                [executable, "x", "-y", f"-o{staging_dir}", str(archive_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                detail: str = (
                    result.stderr.strip() or result.stdout.strip() or f"{executable_name} exited {result.returncode}"
                )
                raise RuntimeError(f"7z extraction failed: {detail}")
            return

        raise ValueError("7z extraction requires py7zr or a 7z-compatible executable.")

    @staticmethod
    def _extract_rar_archive(archive_path: Path, staging_dir: Path) -> None:
        limits = config.NODE_API_MOD_ARCHIVE_LIMITS
        with open_rar_archive(archive_path, archive_label="Archive", limits=limits) as archive:
            entries = validated_rar_entries(archive, archive_label="Archive", limits=limits)
            require_free_disk_space(staging_dir, sum(member.file_size for member, _path in entries))
            extract_rar_entries(archive, entries, staging_dir)

    @classmethod
    def _extract_archive_to_directory(
        cls,
        archive_path: Path,
        staging_dir: Path,
        archive_kind: ArchiveKind,
    ) -> None:
        match archive_kind:
            case ArchiveKind.ZIP:
                cls._extract_zip_archive(archive_path, staging_dir)
            case ArchiveKind.SEVEN_ZIP:
                cls._extract_7z_archive(archive_path, staging_dir)
            case ArchiveKind.RAR:
                cls._extract_rar_archive(archive_path, staging_dir)

    @staticmethod
    def _resolved_archive_root(staging_dir: Path) -> Path:
        entries = tuple(staging_dir.iterdir())
        if len(entries) == 1 and entries[0].is_dir():
            return entries[0]
        return staging_dir

    @staticmethod
    def _symlink_target(src: Path, dst: Path) -> Path:
        if not src.is_absolute():
            return src

        try:
            return Path(os.path.relpath(src, start=dst.parent))
        except ValueError:
            return src

    @staticmethod
    def append_num(pointer: Path) -> Path:
        for i in range(1, 100):
            candidate: Path = pointer.with_stem(f"{pointer.stem}_{i}")
            if not candidate.exists() and not candidate.is_symlink():
                return candidate
        raise RuntimeError("Too many conflicting zip names")

    @staticmethod
    def remove(target: Path, *, silent: bool = False, resolve: bool = False) -> bool:
        log.debug(f"File.Remove; S={int(silent)} R={int(resolve)}: {target=}")
        try:
            path: Path = target.resolve() if resolve else target
        except FileNotFoundError:
            if silent:
                return True
            raise FileNotFoundError(f"remove.resolve.missing.{target=}")

        if not path.exists():
            if silent:
                return True
            raise FileNotFoundError(f"remove.missing.{path=}")

        try:
            if path.is_file() or path.is_symlink():
                path.unlink(missing_ok=True)
            else:
                shutil.rmtree(path)
        except Exception:
            log.exception(f"removal failed: {path}")
            if not silent:
                raise
            return False

        return not path.exists()

    @classmethod
    def link(cls, src: Path, dst: Path, overwrite: bool | None = True) -> Path:
        try:
            if overwrite:
                cls.remove(dst, silent=True)
            elif overwrite is None and dst.exists():
                dst = cls.append_num(dst)
            elif dst.exists():
                raise FileExistsError(f"Can't link to existing {dst=}")
            pointer: Path = dst
            pointer.symlink_to(cls._symlink_target(src, pointer), src.is_dir())
        except Exception:
            log.exception(f"link failed: {overwrite=}\n{src}\n{dst}")
            raise
        return src

    @classmethod
    def move(cls, src: Path, target: Path, overwrite: bool | None = True) -> Path:
        try:
            if overwrite:
                cls.remove(target, silent=True)
            elif overwrite is None:
                target = cls.append_num(target)
            elif target.exists():
                raise FileExistsError(f"Can't move to existing {target=}")
            shutil.move(str(src), str(target))
        except Exception:
            log.exception(f"move failed: {overwrite=}\n{src}\n{target}")
            raise
        return target

    @classmethod
    def copy(cls, src: Path, target: Path, overwrite: bool | None = True) -> Path:
        try:
            if overwrite:
                cls.remove(target, silent=True)
            elif overwrite is None:
                target = cls.append_num(target)
            elif target.exists():
                raise FileExistsError(f"Can't copy to existing {target=}")
            shutil.copy(str(src), str(target))
        except Exception:
            log.exception(f"move failed: {overwrite=}\n{src}\n{target}")
            raise
        return target

    @classmethod
    def extract(
        cls,
        src_file: Path,
        dst_dir: Path,
        overwrite: bool | None = True,
        *,
        validate_root: Callable[[Path], None] | None = None,
    ) -> Path:
        """Stage and validate an archive before replacing its destination."""
        try:
            archive_path = Path(src_file)
            archive_kind = cls._detect_archive_kind(archive_path)
            dst_dir.mkdir(parents=True, exist_ok=True)
            extract_base = dst_dir / archive_path.stem
            if extract_base.exists() or extract_base.is_symlink():
                if overwrite is None:
                    extract_base = cls.append_num(extract_base)
                elif not overwrite:
                    raise FileExistsError(f"Can't extract to existing {extract_base=}")

            with tempfile.TemporaryDirectory(prefix="yukibot-extract-", dir=dst_dir) as temp_dir:
                staging_dir = Path(temp_dir) / "contents"
                staging_dir.mkdir()
                cls._extract_archive_to_directory(archive_path, staging_dir, archive_kind)
                resolved_root = cls._resolved_archive_root(staging_dir)
                if validate_root is not None:
                    validate_root(resolved_root)
                previous = Path(temp_dir) / "previous"
                destination_exists = extract_base.exists() or extract_base.is_symlink()
                if overwrite and destination_exists:
                    extract_base.rename(previous)
                elif destination_exists:
                    raise FileExistsError(f"Can't extract to existing {extract_base=}")
                try:
                    resolved_root.rename(extract_base)
                except BaseException:
                    if previous.exists() or previous.is_symlink():
                        previous.rename(extract_base)
                    raise

        except Exception:
            log.exception(f"extraction failed: {overwrite=}\n{src_file}\n{dst_dir}")
            raise

        return extract_base

    @classmethod
    def compress_file(cls, file: Path, zip_path: Path):
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            zipf.write(file, arcname=file.name)

    @classmethod
    def compress_files(cls, files: Collection[Path], zip_path: Path, arc_base: Path | None = None):
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            for file in files:
                arcname = file.relative_to(arc_base) if arc_base else file.name
                zipf.write(file, arcname)

    @classmethod
    def compress_dir(cls, directory: Path, zip_path: Path, arc_base: Path | None = None):
        base = arc_base or directory
        seen: set[tuple[int, int]] = set()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            for root, dirs, files in directory.walk(follow_symlinks=True):
                root = Path(root)
                stat = root.stat()
                key = (stat.st_dev, stat.st_ino)
                if key in seen:
                    continue
                seen.add(key)
                for dir_ in dirs:
                    dir_path = root / dir_
                    arcname = dir_path.relative_to(base)
                    zipf.writestr(str(arcname) + "/", "")

                for file in files:
                    full_path = root / file
                    arcname = full_path.relative_to(base)
                    zipf.write(full_path, arcname)

    @classmethod
    def compress_dirs(cls, dirs: Collection[Path], zip_path: Path, arc_base: Path | None = None):
        seen: set[tuple[int, int]] = set()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            for directory in dirs:
                if not directory.is_dir():
                    continue
                base = arc_base or directory
                for root, subdirs, files in directory.walk(follow_symlinks=True):
                    root = Path(root)
                    stat = root.stat()
                    key = (stat.st_dev, stat.st_ino)
                    if key in seen:
                        continue
                    seen.add(key)
                    for subdir in subdirs:
                        dir_path = root / subdir
                        arcname = dir_path.relative_to(base)
                        zipf.writestr(str(arcname) + "/", "")

                    for file in files:
                        full_path = root / file
                        arcname = full_path.relative_to(base)
                        zipf.write(full_path, arcname)

    @classmethod
    def compress_paths(cls, paths: Collection[Path], zip_path: Path, arc_base: Path | None = None):
        seen_dirs: set[tuple[int, int]] = set()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            for path in paths:
                if path.is_file():
                    arcname = path.relative_to(arc_base) if arc_base else path.name
                    zipf.write(path, arcname)
                    continue

                if not path.is_dir():
                    raise ValueError(f"Unsupported path type: {path}")

                base = arc_base or path
                for root, subdirs, files in path.walk(follow_symlinks=True):
                    root = Path(root)
                    stat = root.stat()
                    key = (stat.st_dev, stat.st_ino)
                    if key in seen_dirs:
                        continue
                    seen_dirs.add(key)
                    for subdir in subdirs:
                        dir_path = root / subdir
                        arcname = dir_path.relative_to(base)
                        zipf.writestr(str(arcname) + "/", "")

                    for file in files:
                        full_path = root / file
                        arcname = full_path.relative_to(base)
                        zipf.write(full_path, arcname)

    @classmethod
    async def compress(
        cls,
        target: Path | Collection[Path],
        zip_name: str,
        overwrite: bool | None = True,
        arc_base: Path | None = None,
        *,
        unique_output: bool = False,
    ) -> Path:
        zip_path = config.DIR_ZIPS / zip_name
        if unique_output:
            zip_path = zip_path.with_name(f"{zip_path.stem}-{uuid4().hex}.zip")
        if zip_path.exists():
            if overwrite:
                zip_path.unlink()
            elif overwrite is None:
                zip_path = cls.append_num(zip_path)
            else:
                raise FileExistsError(f"{zip_path=} exists and overwrite=False")

        if not zip_path.suffix == ".zip":
            zip_path = zip_path.with_suffix(".zip")

        try:
            if unique_output:
                await run_blocking_cancellable(Event(), cls._compress_to_path, target, zip_path, arc_base)
            else:
                await run_blocking(cls._compress_to_path, target, zip_path, arc_base)
        except BaseException:
            if unique_output:
                zip_path.unlink(missing_ok=True)
            raise
        return zip_path

    @classmethod
    def _compress_to_path(cls, target: Path | Collection[Path], zip_path: Path, arc_base: Path | None) -> None:
        if isinstance(target, Path):
            cls.ensure_valid_path(target)
            if target.is_file():
                cls.compress_file(target, zip_path)
            elif target.is_dir():
                cls.compress_dir(target, zip_path, arc_base)
            else:
                raise ValueError(f"Unsupported path type: {target}")
        else:
            paths = list(target)
            for p in paths:
                cls.ensure_valid_path(p)
            if all(p.is_file() for p in paths):
                cls.compress_files(paths, zip_path, arc_base)

            elif all(p.is_dir() for p in paths):
                cls.compress_dirs(paths, zip_path, arc_base)
            else:
                cls.compress_paths(paths, zip_path, arc_base)

    @staticmethod
    def ensure_valid_path(path: Path):
        if path.is_symlink() and not path.exists():
            raise FileNotFoundError(f"Broken symlink: {path}")

    @staticmethod
    def pointer_size(pointer: Path) -> int:
        total = 0

        try:
            if pointer.is_symlink():
                # Follow symlinks for files, not dirs
                try:
                    resolved = pointer.resolve(strict=True)
                except FileNotFoundError:
                    return 0
                if resolved.is_file():
                    return resolved.stat().st_size
                elif resolved.is_dir():
                    # Don't recurse into symlinked dirs
                    return 0
            elif pointer.is_file():
                return pointer.stat(follow_symlinks=False).st_size
            elif pointer.is_dir():
                for entry in os.scandir(pointer):
                    try:
                        sub = Path(entry.path)
                        total += File_Utils.pointer_size(sub)
                    except FileNotFoundError:
                        continue
        except Exception as xcp:
            log.exception(f"pointer_size failed on {pointer}: {xcp}")
        return total

    @staticmethod
    async def download_temp(attachment: hikari.Attachment) -> Path:
        suffix = Path(getattr(attachment, "filename", "")).suffix
        with tempfile.NamedTemporaryFile(
            prefix="yukibot-discord-attachment-",
            suffix=suffix,
            dir=config.DIR_TMP,
            delete=False,
        ) as handle:
            path = Path(handle.name)

        try:
            async with aiofiles.open(path, "wb") as f:
                async with attachment.stream() as stream:
                    byte_stream = cast(AsyncIterator[bytes], cast(object, stream))
                    async for chunk_bytes in byte_stream:
                        await f.write(chunk_bytes)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return path

    @staticmethod
    def file_set(target: Path, resolve: bool | None = False) -> set[Path]:
        if resolve not in (True, False, None):
            raise ValueError("resolve must be bool or None")  # pyright: ignore[reportUnreachable]

        try:
            entries = list(target.iterdir())
        except Exception:
            log.exception(f"Failed to list directory: {target}")
            return set()

        if resolve is True:
            files = {p.resolve() for p in entries}
        elif resolve is False:
            files = set(entries)
        else:  # resolve is None
            files = {p.resolve() for p in entries} | set(entries)

        log.info(f"filelist @ {target} [{resolve=}] -> {files}")
        return files


# AiviA APasz
