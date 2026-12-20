from __future__ import annotations

import argparse
import json
import shutil
import stat
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

SUITE_ROOT = Path(__file__).resolve().parents[1]
if str(SUITE_ROOT) not in sys.path:
    sys.path.insert(0, str(SUITE_ROOT))

from KoreCommon.suite_paths import (
    get_suite_backup_dir,
    get_suite_datacontrol_dir,
    get_suite_datauser_dir,
    get_suite_root,
)


BACKUP_PREFIX = "korestack-datacontrol-"
BACKUP_RETENTION_DAYS = 30


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _validate_external_backup_dir(backup_dir: Path, protected_roots: tuple[Path, ...]) -> None:
    resolved_backup = backup_dir.resolve()
    for root in protected_roots:
        resolved_root = root.resolve()
        if _is_within(resolved_backup, resolved_root) or _is_within(resolved_root, resolved_backup):
            raise ValueError(f"Backup directory must be separate from protected path: {resolved_root}")


def _validate_data_roots(datacontrol_dir: Path, datauser_dir: Path) -> None:
    datacontrol = datacontrol_dir.resolve()
    datauser = datauser_dir.resolve()
    if _is_within(datauser, datacontrol) or _is_within(datacontrol, datauser):
        raise ValueError("datacontrol and datauser must be separate directories.")


def _prune_old_backups(
    backup_dir: Path,
    *,
    now: datetime,
    retention_days: int,
) -> None:
    threshold = (now - timedelta(days=retention_days)).timestamp()
    for candidate in backup_dir.glob(f"{BACKUP_PREFIX}*.zip"):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        if candidate.stat().st_mtime < threshold:
            candidate.unlink()


def backup_datacontrol(
    source_dir: Path,
    backup_dir: Path,
    *,
    now: datetime | None = None,
    retention_days: int = BACKUP_RETENTION_DAYS,
) -> Path:
    source = source_dir.resolve()
    destination = backup_dir.resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"datacontrol directory does not exist: {source}")
    if _is_within(destination, source):
        raise ValueError("Backup directory must not be inside datacontrol.")
    if retention_days < 0:
        raise ValueError("Backup retention must be zero or more days.")

    timestamp = now or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    timestamp = timestamp.astimezone(timezone.utc)
    destination.mkdir(parents=True, exist_ok=True)
    archive_path = destination / f"{BACKUP_PREFIX}{timestamp.strftime('%Y%m%dT%H%M%S.%fZ')}.zip"
    temporary_path = archive_path.with_suffix(".zip.tmp")
    file_count = 0
    total_bytes = 0

    try:
        with zipfile.ZipFile(temporary_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for entry in sorted(source.rglob("*")):
                if entry.is_symlink():
                    raise ValueError(f"Symlinks are not supported in datacontrol backups: {entry}")
                if not entry.is_file():
                    continue
                relative_path = entry.relative_to(source).as_posix()
                archive.write(entry, f"datacontrol/{relative_path}")
                file_count += 1
                total_bytes += entry.stat().st_size
            manifest = {
                "scope": "datacontrol",
                "created_at": timestamp.isoformat(),
                "file_count": file_count,
                "total_bytes": total_bytes,
            }
            archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
        temporary_path.replace(archive_path)
    except Exception:
        if temporary_path.exists():
            temporary_path.unlink()
        raise

    _prune_old_backups(destination, now=timestamp, retention_days=retention_days)
    return archive_path


def _safe_archive_path(stage_dir: Path, member_name: str) -> Path:
    if "\\" in member_name or ":" in member_name:
        raise ValueError(f"Invalid backup archive path: {member_name}")
    member = PurePosixPath(member_name)
    if member.is_absolute() or any(part in {"", ".", ".."} for part in member.parts):
        raise ValueError(f"Invalid backup archive path: {member_name}")
    if not member.parts or member.parts[0] != "datacontrol":
        raise ValueError(f"Unexpected file in datacontrol backup: {member_name}")
    target = stage_dir.joinpath(*member.parts[1:]).resolve()
    if not _is_within(target, stage_dir.resolve()):
        raise ValueError(f"Backup archive path escapes restore directory: {member_name}")
    return target


def restore_datacontrol(archive_path: Path, target_dir: Path) -> Path:
    archive_file = archive_path.resolve()
    target = target_dir.resolve()
    if not archive_file.is_file():
        raise FileNotFoundError(f"Backup archive does not exist: {archive_file}")
    if target.exists():
        raise FileExistsError(
            f"Restore target already exists: {target}. Move it aside before restoring."
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{target.name}-restore-", dir=target.parent))
    try:
        with zipfile.ZipFile(archive_file, "r") as archive:
            try:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("Backup archive has no valid manifest.") from exc
            if not isinstance(manifest, dict) or manifest.get("scope") != "datacontrol":
                raise ValueError("Backup archive is not a datacontrol snapshot.")

            restored_files = 0
            restored_bytes = 0
            restored_paths: set[Path] = set()
            manifest_count = 0
            for member in archive.infolist():
                if member.filename == "manifest.json":
                    manifest_count += 1
                    if manifest_count > 1:
                        raise ValueError("Backup archive contains duplicate manifests.")
                    continue
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise ValueError(f"Symlinks are not supported in backups: {member.filename}")
                output_path = _safe_archive_path(stage_dir, member.filename)
                if output_path in restored_paths:
                    raise ValueError(f"Backup archive contains a duplicate path: {member.filename}")
                restored_paths.add(output_path)
                if member.is_dir():
                    output_path.mkdir(parents=True, exist_ok=True)
                    continue
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member, "r") as source, output_path.open("wb") as target_file:
                    shutil.copyfileobj(source, target_file)
                restored_files += 1
                restored_bytes += output_path.stat().st_size

            if manifest.get("file_count") != restored_files:
                raise ValueError("Backup archive file count does not match its manifest.")
            if "total_bytes" in manifest and manifest["total_bytes"] != restored_bytes:
                raise ValueError("Backup archive byte count does not match its manifest.")
        stage_dir.rename(target)
    except Exception:
        try:
            shutil.rmtree(stage_dir)
        except OSError as cleanup_error:
            raise RuntimeError(
                f"Restore failed and could not remove temporary directory {stage_dir}: {cleanup_error}"
            ) from cleanup_error
        raise
    return target


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Back up or restore KoreStack datacontrol state.")
    commands = parser.add_subparsers(dest="command", required=True)

    backup = commands.add_parser("backup", help="Create an external datacontrol snapshot.")
    backup.add_argument(
        "--services-stopped",
        action="store_true",
        required=True,
        help="Confirm all KoreStack services are stopped for a consistent snapshot.",
    )

    restore = commands.add_parser("restore", help="Restore a snapshot into a new datacontrol directory.")
    restore.add_argument("archive", type=Path)
    restore.add_argument(
        "--services-stopped",
        action="store_true",
        required=True,
        help="Confirm all KoreStack services are stopped before restoring.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        datacontrol_dir = get_suite_datacontrol_dir()
        datauser_dir = get_suite_datauser_dir()
        _validate_data_roots(datacontrol_dir, datauser_dir)
        if args.command == "backup":
            backup_dir = get_suite_backup_dir()
            _validate_external_backup_dir(
                backup_dir,
                (get_suite_root(), datacontrol_dir, datauser_dir),
            )
            archive = backup_datacontrol(datacontrol_dir, backup_dir)
            print(f"Created datacontrol backup: {archive}")
            return 0

        restored = restore_datacontrol(args.archive, datacontrol_dir)
        print(f"Restored datacontrol to: {restored}")
        return 0
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        print(f"Backup/restore failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
