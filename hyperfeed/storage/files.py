"""The only module that reads and writes files (architecture rule).

Everything else asks for a named path under a known root and gets JSON back.
Writes are atomic (temp file + rename). Immutable writes refuse to overwrite.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import secrets
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Iterator


class AlreadyExists(Exception):
    pass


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


def write_json(path: Path, obj: Any, *, immutable: bool = False) -> Path:
    path = Path(path)
    if immutable and path.exists():
        raise AlreadyExists(str(path))
    _atomic_write(path, (json.dumps(obj, indent=1, ensure_ascii=False) + "\n").encode())
    return path


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text())


def append_jsonl(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[Any]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_text(path: Path, text: str) -> Path:
    _atomic_write(Path(path), text.encode())
    return Path(path)


def read_text(path: Path) -> str:
    return Path(path).read_text()


def read_bytes(path: Path) -> bytes:
    return Path(path).read_bytes()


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


def exists(path: Path) -> bool:
    return Path(path).exists()


def list_files(root: Path, pattern: str = "*") -> list[Path]:
    root = Path(root)
    return sorted(root.glob(pattern)) if root.exists() else []


def iter_dirs(root: Path) -> Iterator[Path]:
    root = Path(root)
    if root.exists():
        yield from sorted(p for p in root.iterdir() if p.is_dir())


if __name__ == "__main__":
    import shutil
    d = Path(tempfile.mkdtemp())
    try:
        p = write_json(d / "a" / "x.json", {"k": 1}, immutable=True)
        assert read_json(p) == {"k": 1}
        try:
            write_json(p, {}, immutable=True)
            raise SystemExit("immutable write did not refuse")
        except AlreadyExists:
            pass
        append_jsonl(d / "l.jsonl", {"a": 1}); append_jsonl(d / "l.jsonl", {"a": 2})
        assert [r["a"] for r in read_jsonl(d / "l.jsonl")] == [1, 2]
        print("storage OK")
    finally:
        shutil.rmtree(d)
