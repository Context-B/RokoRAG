# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class MountIdentityError(RuntimeError):
    """Raised when a configured source cannot be safely resolved or verified."""


@dataclass(frozen=True, slots=True)
class MountIdentity:
    relative_path: str
    runtime_path: str
    device_id: str
    directory_id: str


def normalize_relative_path(value: str) -> str:
    candidate = value.strip().replace("\\", "/")
    if not candidate:
        raise MountIdentityError("Enter a folder beneath the canonical source root.")
    if "\x00" in candidate:
        raise MountIdentityError("NUL characters are not allowed in folder paths.")
    path = PurePosixPath(candidate)
    if (
        path.is_absolute()
        or candidate.startswith("/")
        or (path.parts and path.parts[0].endswith(":"))
    ):
        raise MountIdentityError("Enter a path relative to the canonical source root.")
    if any(part in {"", ".", ".."} for part in path.parts):
        raise MountIdentityError(
            "Parent traversal is not allowed."
        )
    normalized = path.as_posix()
    return normalized


class MountIdentityService:
    def __init__(
        self,
        runtime_root: str | os.PathLike[str] | None = None,
        *,
        mountinfo_path: str | os.PathLike[str] = "/proc/self/mountinfo",
    ) -> None:
        self.runtime_root = Path(
            runtime_root
            or os.environ.get("CRAWL_RUNTIME_ROOT")
            or "/data/rokorag/sources/local"
        )
        self.mountinfo_path = Path(mountinfo_path)

    def source_mount_identity(self) -> str:
        """Return a process-lifetime token for the mounted storage-source root."""
        try:
            root = self.runtime_root.resolve(strict=True)
            if not root.is_dir():
                raise MountIdentityError(
                    "The configured storage-source root is not a directory."
                )
            if self.mountinfo_path.is_file():
                for line in self.mountinfo_path.read_text(encoding="utf-8").splitlines():
                    fields = line.split()
                    if len(fields) < 10 or "-" not in fields:
                        continue
                    mount_point = self._decode_mount_field(fields[4])
                    if Path(mount_point) != root:
                        continue
                    separator = fields.index("-")
                    if len(fields) <= separator + 2:
                        break
                    return "|".join(
                        (
                            fields[0],
                            fields[2],
                            self._decode_mount_field(fields[3]),
                            self._decode_mount_field(fields[4]),
                            fields[separator + 1],
                            self._decode_mount_field(fields[separator + 2]),
                        )
                    )
                raise MountIdentityError(
                    "The configured storage-source root is not mounted. Refusing "
                    "to read an underlying fallback directory."
                )
            if not os.path.ismount(root):
                raise MountIdentityError(
                    "The configured storage-source root is not mounted."
                )
            stat = root.stat()
            return f"fallback|{stat.st_dev}|{stat.st_ino}"
        except MountIdentityError:
            raise
        except OSError as error:
            raise MountIdentityError(
                "The configured storage-source root is unavailable to RokoRAG."
            ) from error

    @staticmethod
    def _decode_mount_field(value: str) -> str:
        return (
            value.replace(r"\040", " ")
            .replace(r"\011", "\t")
            .replace(r"\012", "\n")
            .replace(r"\134", "\\")
        )

    def inspect(self, relative_path: str) -> MountIdentity:
        normalized = normalize_relative_path(relative_path)
        try:
            root = self.runtime_root.resolve(strict=True)
            target = root.joinpath(*PurePosixPath(normalized).parts).resolve(strict=True)
            if os.path.commonpath((str(root), str(target))) != str(root):
                raise MountIdentityError(
                    "The watched folder resolves outside the canonical source root."
                )
            if not target.is_dir():
                raise MountIdentityError(
                    f"The watched folder is not an available directory: {normalized}"
                )
            with os.scandir(target):
                pass
            stat = target.stat()
        except MountIdentityError:
            raise
        except OSError as error:
            raise MountIdentityError(
                f"The watched folder is unavailable: {normalized} ({error})"
            ) from error
        return MountIdentity(
            relative_path=normalized,
            runtime_path=str(target),
            device_id=str(stat.st_dev),
            directory_id=str(stat.st_ino),
        )

    def list_available_folders(self, parent_path: str = "") -> tuple[str, ...]:
        try:
            root = self.runtime_root.resolve(strict=True)
            normalized_parent = (
                normalize_relative_path(parent_path) if parent_path.strip() else ""
            )
            parent = (
                root.joinpath(*PurePosixPath(normalized_parent).parts).resolve(
                    strict=True
                )
                if normalized_parent
                else root
            )
            if os.path.commonpath((str(root), str(parent))) != str(root):
                raise MountIdentityError(
                    "The folder browser path resolves outside the storage source."
                )
            if not parent.is_dir():
                raise MountIdentityError(
                    "The folder browser path is not an available directory."
                )
            folders = []
            with os.scandir(parent) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=True):
                        continue
                    target = Path(entry.path).resolve(strict=True)
                    if os.path.commonpath((str(root), str(target))) != str(root):
                        continue
                    folders.append(
                        PurePosixPath(normalized_parent, entry.name).as_posix()
                        if normalized_parent
                        else entry.name
                    )
            return tuple(sorted(folders, key=str.casefold))
        except OSError as error:
            raise MountIdentityError(
                "The configured source root is unavailable to RokoRAG."
            ) from error

    def verify(
        self,
        relative_path: str,
        expected_device_id: str | None,
        expected_directory_id: str | None,
    ) -> MountIdentity:
        if not expected_device_id or not expected_directory_id:
            raise MountIdentityError(
                f"The watched folder has no recorded filesystem identity: {relative_path}"
            )
        current = self.inspect(relative_path)
        if (
            current.device_id != expected_device_id
            or current.directory_id != expected_directory_id
        ):
            raise MountIdentityError(
                "The watched folder changed while the indexing inventory was being "
                f"built: {relative_path}. No index changes were committed; retry "
                "after the storage source is stable."
            )
        return current
