"""Shared types used by the filesystem readers."""
from dataclasses import dataclass
from typing import Any, Optional


class FsError(Exception):
    """A problem reading the Mac filesystem."""


@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int = 0
    mtime: Optional[float] = None      # unix seconds
    is_symlink: bool = False
    ref: Any = None                    # filesystem specific handle


def human_size(n):
    n = float(n or 0)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
