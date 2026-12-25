"""The only module that reads and writes files (architecture rule).

Writes are atomic (temp file + rename). The rest of what a night makes is in
the database.
"""

from __future__ import annotations

import gzip
import io
import os
import secrets
import tarfile
import tempfile
from pathlib import Path


def _atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def tar_gz(contents: dict[str, bytes]) -> bytes:
    """One archive of {path: content}; the same contents give the same bytes."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for path, content in sorted(contents.items()):
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(content), 0o644
            tar.addfile(info, io.BytesIO(content))
    return gzip.compress(out.getvalue(), mtime=0)


def secret(path: Path) -> str:
    """The random key kept at `path`, made on first use."""
    path = Path(path)
    if not path.exists():
        _atomic_write(path, secrets.token_urlsafe(50).encode())
    return path.read_text()


if __name__ == "__main__":
    assert tar_gz({"b": b"2", "a": b"1"}) == tar_gz({"a": b"1", "b": b"2"})
    print("storage OK")
