"""Private, dependency-free storage and source identity for research helpers."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile


VERSION = 1
MAX_SOURCE_BYTES = 64 * 1024 * 1024


def reject_symlinks(path: Path) -> Path:
    path = path.expanduser().absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError(f"symbolic links are not accepted: {path}")
    return path.resolve()


def private_dir(path: Path) -> Path:
    path = reject_symlinks(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def write_private(path: Path, text: str) -> None:
    reject_symlinks(path)
    private_dir(path.parent)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".research-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, value: object) -> None:
    write_private(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def load_json(path: Path) -> dict:
    reject_symlinks(path)
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError("JSON artifact exceeds size limit")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("JSON artifact must be an object")
    return value


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_bytes(path: Path) -> bytes:
    reject_symlinks(path)
    if not path.is_file() or path.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError(f"not a regular source within size limit: {path}")
    with path.open("rb") as stream:
        data = stream.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("source grew beyond size limit")
    return data


def checked_span(span: dict, line_count: int) -> tuple[int, int]:
    start, end = span.get("start_line"), span.get("end_line")
    if (type(start) is not int or type(end) is not int
            or not 1 <= start <= end <= line_count):
        raise ValueError(f"invalid inclusive line span: {start}..{end}")
    return start, end


def emit(value: dict) -> None:
    """Machine-readable command result, not application logging."""
    import sys
    sys.stdout.write(json.dumps(value, ensure_ascii=False) + "\n")
