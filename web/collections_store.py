"""Shared project-local favorites and search history."""

from __future__ import annotations

import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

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


class DamagedCollections(ValueError):
    pass


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"library": [], "searches": []}
    except ValueError as error:
        raise DamagedCollections("Invalid collections file") from error
    if not isinstance(data, dict) or any(
        not isinstance(entries, list)
        or any(not isinstance(entry, dict) or not isinstance(entry.get("key"), str)
               for entry in entries)
        for entries in (data.get("library"), data.get("searches"))
    ):
        raise DamagedCollections("Invalid collections file")
    return data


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
    """Merge a validated backup, keeping a copy of any damaged file."""
    with _locked(path):
        try:
            data = _read(path)
        except DamagedCollections:
            damaged = path.with_name(f"{path.stem}.damaged-{uuid4().hex}{path.suffix}")
            shutil.copyfile(path, damaged)
            data = {"library": [], "searches": []}
        for name in ("library", "searches"):
            items = {item["key"]: item for item in data[name]}
            for entry in backup[name]:
                items.setdefault(entry["key"], entry)
            data[name] = list(items.values())
        _write(path, data)
        return data
