"""Shared project-local favorites and search history."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"library": [], "searches": []}


def read_collections(path: Path) -> dict:
    with _locked(path):
        return _read(path)


def update_collections(path: Path, name: str, mode: str, entries: list[dict]) -> dict:
    with _locked(path):
        data = _read(path)
        items = {item["key"]: item for item in data[name]}
        for item in entries:
            key = item["key"]
            if mode == "remove":
                items.pop(key, None)
            elif key not in items or mode == "save":
                items[key] = item
        data[name] = list(items.values())
        _write(path, data)
        return data


def _write(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def restore_collections(path: Path, backup: dict) -> dict:
    """Merge missing entries from a validated backup in one write."""
    with _locked(path):
        data = _read(path)
        for name in ("library", "searches"):
            items = {item["key"]: item for item in data[name]}
            for entry in backup[name]:
                items.setdefault(entry["key"], entry)
            data[name] = list(items.values())
        _write(path, data)
        return data
