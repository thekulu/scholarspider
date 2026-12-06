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

MAX_DELETION_BATCHES = 20
COLLECTIONS = ("library", "searches", "strategies")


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
    if not isinstance(data, dict) or not all(
        _valid_items(data.get(name)) for name in ("library", "searches")
    ) or not _valid_items(data.get("strategies", [])):
        raise DamagedCollections("Invalid collections file")
    deleted = data.get("deleted", {})
    if not isinstance(deleted, dict) or any(
        not isinstance(batches, list) or any(
            not isinstance(batch, dict) or not isinstance(batch.get("id"), str)
            or not _valid_items(batch.get("entries"))
            for batch in batches
        )
        for batches in deleted.values()
    ):
        raise DamagedCollections("Invalid deletion history")
    return data


def _valid_items(entries: object) -> bool:
    return isinstance(entries, list) and all(
        isinstance(entry, dict) and isinstance(entry.get("key"), str) for entry in entries
    )


def collections_summary(data: dict) -> dict:
    result = {name: data[name] for name in ("library", "searches")}
    if data.get("strategies"):
        result["strategies"] = data["strategies"]
    latest = {
        name: {"id": batches[-1]["id"], "count": len(batches[-1]["entries"])}
        for name, batches in data.get("deleted", {}).items() if batches
    }
    if latest:
        result["latestDeletion"] = latest
    return result


def read_collections(path: Path) -> dict:
    with _locked(path):
        return _read(path)


def update_collections(path: Path, name: str, mode: str, entries: list[dict]) -> dict:
    with _locked(path):
        data = _read(path)
        items = {item["key"]: item for item in data.get(name, [])}
        if mode in ("remove", "clear"):
            keys = {item["key"] for item in entries}
            if mode == "clear":
                keys = set(items)
            elif name == "searches":
                queries = {_query_key(items[key]) for key in keys & items.keys()}
                queries.discard("")
                keys.update(key for key, item in items.items() if _query_key(item) in queries)
            removed = [items.pop(key) for key in tuple(items) if key in keys]
            if removed and name != "strategies":
                batches = data.setdefault("deleted", {}).setdefault(name, [])
                batches.append({"id": uuid4().hex, "entries": removed})
                del batches[:-MAX_DELETION_BATCHES]
        elif mode == "undo":
            batches = data.get("deleted", {}).get(name, [])
            if not batches or batches[-1]["id"] != entries[0]["key"]:
                raise DeletionChanged("The latest deletion has changed")
            queries = {_query_key(item) for item in items.values()} - {""}
            for item in batches.pop()["entries"]:
                if name != "searches" or _query_key(item) not in queries:
                    items.setdefault(item["key"], item)
            if not batches:
                del data["deleted"][name]
                if not data["deleted"]:
                    del data["deleted"]
        elif mode == "organize":
            for change in entries:
                if (item := items.get(change["key"])) is None:
                    continue
                if "group" in change:
                    item["group"] = change["group"].strip()
                remove = {tag.strip() for tag in change.get("removeTags", [])}
                tags = dict.fromkeys([*item.get("tags", []), *(tag.strip() for tag in change.get("addTags", []))])
                item["tags"] = [tag for tag in tags if tag and tag not in remove]
        else:
            for item in entries:
                key = item["key"]
                if key not in items or mode == "save":
                    items[key] = {**items.get(key, {}), **item} if name == "library" else item
        data[name] = list(items.values())
        _write(path, data)
        return data


class DeletionChanged(ValueError):
    pass


def _query_key(item: dict) -> str:
    return str(item.get("query") or "").strip().lower()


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
        for name in COLLECTIONS:
            if name not in backup:
                continue
            items = {item["key"]: item for item in data.get(name, [])}
            for entry in backup[name]:
                items.setdefault(entry["key"], entry)
            data[name] = list(items.values())
        _write(path, data)
        return data
