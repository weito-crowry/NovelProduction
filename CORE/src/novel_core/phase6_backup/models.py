from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST_VERSION = 1
GENERATOR_VERSION = "1.0"
CHUNK_SIZE = 1024 * 1024
ROOT_ROLES = frozenset(
    {"archive", "isolated_archive", "registry", "internal_archive", "novel"}
)
ALIAS_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$", re.ASCII)
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$", re.ASCII)


class BackupError(RuntimeError):
    """An expected, redacted failure in a backup or restore operation."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class SourceRoot:
    role: str
    alias: str
    path: Path

    def validated(self) -> SourceRoot:
        if self.role not in ROOT_ROLES or ALIAS_PATTERN.fullmatch(self.alias) is None:
            raise BackupError("invalid_source_root_selector")
        if not self.path.exists() or _is_link(self.path):
            raise BackupError("source_root_missing_or_linked")
        return SourceRoot(self.role, self.alias, self.path.resolve(strict=True))


@dataclass(frozen=True, slots=True)
class AssetCandidate:
    asset_id: str
    root_role: str
    root_alias: str
    source_path: Path
    source_relative_path: str
    backup_relative_path: str
    kind: str
    workspace_key: str
    size_bytes: int
    source_mtime_ns: int


@dataclass(frozen=True, slots=True)
class DatabaseCandidate:
    asset_id: str
    root_role: str
    root_alias: str
    source_path: Path
    source_relative_path: str
    backup_relative_path: str
    workspace_key: str
    workspace_source_path: Path


@dataclass(frozen=True, slots=True)
class Inventory:
    roots: tuple[SourceRoot, ...]
    assets: tuple[AssetCandidate, ...]
    databases: tuple[DatabaseCandidate, ...]
    estimated_bytes: int


@dataclass(frozen=True, slots=True)
class OperationResult:
    status: str
    backup_set_id: str
    path: Path
    reused_existing: bool = False


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_utc(value: object) -> bool:
    if not isinstance(value, str) or not value.endswith("Z"):
        return False
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return False
    return True


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sha256_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb", buffering=0) as stream:
        while chunk := stream.read(CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def sha256_stream_copy(source: Path, destination: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with source.open("rb", buffering=0) as input_stream:
        with destination.open("xb", buffering=0) as output_stream:
            while chunk := input_stream.read(CHUNK_SIZE):
                output_stream.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            output_stream.flush()
            os.fsync(output_stream.fileno())
    return size, digest.hexdigest()


def atomic_write_json(path: Path, value: Any) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4_hex()}.tmp")
    payload = canonical_json_bytes(value) + b"\n"
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BackupError("invalid_json_document") from exc
    if not isinstance(value, dict):
        raise BackupError("invalid_json_document")
    return value


def safe_relative_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise BackupError("unsafe_relative_path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise BackupError("unsafe_relative_path")
    if path.parts and ":" in path.parts[0]:
        raise BackupError("unsafe_relative_path")
    return path.as_posix()


def path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
    except ValueError:
        return False
    return True


def validate_destination(path: Path, sources: tuple[SourceRoot, ...]) -> Path:
    ensure_no_links(path, include_leaf=False)
    if _is_link(path):
        raise BackupError("destination_is_link")
    resolved = path.resolve(strict=False)
    for parent in (resolved, *resolved.parents):
        if _is_link(parent):
            raise BackupError("destination_path_contains_link")
        if (parent / ".git").exists():
            raise BackupError("destination_inside_repository")
    for root in sources:
        source = root.path.resolve(strict=False)
        if path_is_within(resolved, source) or path_is_within(source, resolved):
            raise BackupError("source_destination_overlap")
    return resolved


def check_capacity(path: Path, estimated_bytes: int) -> None:
    existing = path
    while not existing.exists():
        if existing.parent == existing:
            raise BackupError("destination_parent_missing")
        existing = existing.parent
    if not existing.is_dir() or not os.access(existing, os.W_OK):
        raise BackupError("destination_not_writable")
    if shutil.disk_usage(existing).free < estimated_bytes:
        raise BackupError("insufficient_destination_space")


def ensure_no_links(path: Path, *, include_leaf: bool = True) -> None:
    current = path if include_leaf else path.parent
    while True:
        if _is_link(current):
            raise BackupError("path_contains_link")
        if current.parent == current:
            return
        current = current.parent


def ensure_safe_child(root: Path, relative_path: str) -> Path:
    clean_relative = safe_relative_path(relative_path)
    target = root.joinpath(*PurePosixPath(clean_relative).parts)
    if not path_is_within(target, root):
        raise BackupError("unsafe_relative_path")
    current = root
    for part in PurePosixPath(clean_relative).parts:
        current = current / part
        if _is_link(current):
            raise BackupError("path_contains_link")
    return target


def _is_link(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction and is_junction())
    except OSError:
        return True


def uuid4_hex() -> str:
    import uuid

    return uuid.uuid4().hex


def is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def dump_redacted_report(
    *,
    status: str,
    backup_set_id: str,
    file_count: int = 0,
    database_count: int = 0,
    bytes_total: int = 0,
    checks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "report_version": 1,
        "status": status,
        "backup_set_id": backup_set_id,
        "file_count": file_count,
        "database_count": database_count,
        "bytes_total": bytes_total,
        "checks": checks or {},
    }


def validate_quiescence_evidence(
    evidence: dict[str, Any], roots: tuple[SourceRoot, ...]
) -> None:
    expected_aliases = sorted(root.alias for root in roots)
    if (
        evidence.get("format_version") != 1
        or evidence.get("mode") != "offline-writer-quiescence"
        or evidence.get("writers_stopped") is not True
        or evidence.get("operator_attested") is not True
        or evidence.get("verification_method") != "all_writer_owners_confirmed_stopped"
        or sorted(evidence.get("source_root_aliases", [])) != expected_aliases
        or not parse_utc(evidence.get("checked_at_utc"))
    ):
        raise BackupError("quiescence_evidence_invalid")


def quiescence_evidence_sha256(evidence: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(evidence)).hexdigest()


def _set_failure_context(
    context: dict[str, Any],
    phase_code: str,
    asset_ordinal: int | None = None,
    asset_kind: str | None = None,
) -> None:
    context.update(
        phase_code=phase_code, asset_ordinal=asset_ordinal, asset_kind=asset_kind
    )


def _failure_diagnostics(
    exc: Exception, context: dict[str, Any]
) -> dict[str, str | int | None]:
    phase_code = context.get("phase_code")
    exception_type = type(exc).__name__
    asset_ordinal = context.get("asset_ordinal")
    asset_kind = context.get("asset_kind")
    return {
        "last_failure_phase_code": phase_code
        if isinstance(phase_code, str)
        else "backup_operation",
        "last_failure_exception_type": (
            exception_type if exception_type.isidentifier() else "UnknownException"
        ),
        "last_failure_errno": _integer_exception_attribute(exc, "errno"),
        "last_failure_winerror": _integer_exception_attribute(exc, "winerror"),
        "last_failure_asset_ordinal": (
            asset_ordinal
            if isinstance(asset_ordinal, int) and not isinstance(asset_ordinal, bool)
            else None
        ),
        "last_failure_asset_kind": asset_kind if isinstance(asset_kind, str) else None,
    }


def _integer_exception_attribute(exc: Exception, name: str) -> int | None:
    value = getattr(exc, name, None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None
