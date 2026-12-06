#!/usr/bin/env python3
"""Explicit maintenance commands for the opt-in S-Lite SQLite store."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from slite_feed_bridge import (
    SliteFeedBridge,
    SliteSqliteStore,
    _load_foundation,
    _load_foundation_bundle,
)


def _parse_args() -> argparse.Namespace:
    repository_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(add_help=False)
    subcommands = parser.add_subparsers(dest="command", required=True)
    bootstrap = subcommands.add_parser("bootstrap", add_help=False)
    bootstrap.add_argument("--database-path", type=Path, required=True)
    backup = subcommands.add_parser("backup", add_help=False)
    backup.add_argument("--database-path", type=Path, required=True)
    backup.add_argument("--backup-path", type=Path, required=True)
    restore = subcommands.add_parser("restore", add_help=False)
    restore.add_argument("--database-path", type=Path, required=True)
    restore.add_argument("--backup-path", type=Path, required=True)
    restore.add_argument("--offline", action="store_true")
    activate = subcommands.add_parser("activate-snapshot", add_help=False)
    activate.add_argument("--database-path", type=Path, required=True)
    activate.add_argument("--snapshot-id", required=True)
    activate.add_argument("--offline", action="store_true")
    for command in (bootstrap, backup, restore, activate):
        command.add_argument(
            "--foundation-root",
            type=Path,
            default=repository_root / "packages" / "noticepilot-knu-crawler",
        )
    return parser.parse_args()


def bootstrap(database_path: Path, foundation_root: Path) -> None:
    SliteSqliteStore.validate_new_target(database_path)
    _load_foundation(foundation_root)
    created = SliteSqliteStore.bootstrap_new(database_path)
    created.close()
    verified = SliteSqliteStore.open_existing(database_path)
    verified.close()


def _require_absolute_paths(*paths: Path) -> None:
    if any(not path.is_absolute() for path in paths):
        raise RuntimeError("S-Lite maintenance paths must be absolute")


def _require_foundation_root(foundation_root: Path) -> None:
    if not foundation_root.is_absolute() or not foundation_root.is_dir():
        raise RuntimeError("Foundation root must be an absolute existing directory")


def _require_private_target_or_missing(path: Path) -> None:
    SliteSqliteStore._require_private_directory(path.parent)
    try:
        SliteSqliteStore._require_private_regular_file(path)
    except RuntimeError as error:
        if not path.exists() and not path.is_symlink():
            return
        raise error


def _require_distinct_source_and_destination(source: Path, destination: Path) -> None:
    source_path = os.path.normcase(os.path.abspath(os.fspath(source)))
    destination_path = os.path.normcase(os.path.abspath(os.fspath(destination)))
    if source_path == destination_path:
        raise RuntimeError("S-Lite source and destination must differ")
    try:
        if os.path.samefile(source, destination):
            raise RuntimeError("S-Lite source and destination must differ")
    except FileNotFoundError:
        pass


def _private_temporary_file(parent: Path, stem: str) -> tuple[Path, tuple[int, int]]:
    descriptor, raw_path = tempfile.mkstemp(prefix=f".{stem}.", suffix=".tmp", dir=parent)
    try:
        os.fchmod(descriptor, 0o600)
        created = os.fstat(descriptor)
        return Path(raw_path), (created.st_dev, created.st_ino)
    finally:
        os.close(descriptor)


def _remove_owned_temporary_file(path: Path, identity: tuple[int, int]) -> None:
    if SliteSqliteStore._same_regular_file(path, identity):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def _fsync_file(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _validate_database(
    database_path: Path,
    foundation_root: Path,
    bootstrap_bundle: object | None = None,
) -> object:
    SliteSqliteStore._require_private_directory(database_path.parent)
    SliteSqliteStore._require_private_regular_file(database_path)
    connection = sqlite3.connect(database_path, timeout=5)
    try:
        integrity_rows = list(connection.execute("PRAGMA integrity_check"))
        if integrity_rows != [("ok",)]:
            raise RuntimeError("S-Lite database integrity check failed")
    finally:
        connection.close()
    bundle = (
        bootstrap_bundle
        if bootstrap_bundle is not None
        else _load_foundation_bundle(foundation_root)
    )
    bridge = SliteFeedBridge(
        foundation_root,
        database_path,
        bootstrap_bundle=bundle,
    )
    bridge.close()
    return bundle


def backup(database_path: Path, backup_path: Path, foundation_root: Path) -> None:
    _require_absolute_paths(database_path, backup_path)
    bootstrap_bundle = _validate_database(database_path, foundation_root)
    _require_private_target_or_missing(backup_path)
    _require_distinct_source_and_destination(database_path, backup_path)

    temporary_path, temporary_identity = _private_temporary_file(
        backup_path.parent, backup_path.name
    )
    try:
        source = sqlite3.connect(database_path, timeout=5)
        destination = sqlite3.connect(temporary_path, timeout=5)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        os.chmod(temporary_path, 0o600)
        _validate_database(temporary_path, foundation_root, bootstrap_bundle)
        _fsync_file(temporary_path)
        _require_private_target_or_missing(backup_path)
        os.replace(temporary_path, backup_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            _remove_owned_temporary_file(temporary_path, temporary_identity)


def restore(
    database_path: Path,
    backup_path: Path,
    foundation_root: Path,
    *,
    offline: bool,
) -> None:
    if not offline:
        raise RuntimeError("S-Lite restore requires offline confirmation")
    _require_absolute_paths(database_path, backup_path)
    bootstrap_bundle = _validate_database(backup_path, foundation_root)
    _require_private_target_or_missing(database_path)
    _require_distinct_source_and_destination(backup_path, database_path)

    temporary_path, temporary_identity = _private_temporary_file(
        database_path.parent, database_path.name
    )
    try:
        with backup_path.open("rb") as source, temporary_path.open("wb") as destination:
            shutil.copyfileobj(source, destination)
            destination.flush()
            os.fsync(destination.fileno())
        os.chmod(temporary_path, 0o600)
        _validate_database(temporary_path, foundation_root, bootstrap_bundle)
        _fsync_file(temporary_path)
        _require_private_target_or_missing(database_path)
        os.replace(temporary_path, database_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            _remove_owned_temporary_file(temporary_path, temporary_identity)


def activate_snapshot(
    database_path: Path,
    foundation_root: Path,
    snapshot_id: str,
    *,
    offline: bool,
) -> None:
    if not offline:
        raise RuntimeError("S-Lite snapshot activation requires offline confirmation")
    _require_absolute_paths(database_path)
    _require_foundation_root(foundation_root)
    bridge = SliteFeedBridge(foundation_root, database_path)
    try:
        bridge.activate_snapshot(snapshot_id)
    finally:
        bridge.close()


def main() -> int:
    args = _parse_args()
    try:
        if args.command == "bootstrap":
            bootstrap(args.database_path, args.foundation_root)
            result = {"status": "bootstrapped"}
        elif args.command == "backup":
            backup(args.database_path, args.backup_path, args.foundation_root)
            result = {"status": "backed_up"}
        elif args.command == "restore":
            restore(
                args.database_path,
                args.backup_path,
                args.foundation_root,
                offline=args.offline,
            )
            result = {"status": "restored"}
        elif args.command == "activate-snapshot":
            activate_snapshot(
                args.database_path,
                args.foundation_root,
                args.snapshot_id,
                offline=args.offline,
            )
            result = {"status": "snapshot_activated"}
        else:  # argparse limits this, but keep command dispatch fail-closed.
            raise RuntimeError("unsupported S-Lite maintenance command")
    except Exception:
        print("S-Lite maintenance failed.", file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
