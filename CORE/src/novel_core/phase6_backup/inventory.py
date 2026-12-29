from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from pathlib import Path

from novel_core.phase6_backup.models import (
    AssetCandidate,
    BackupError,
    DatabaseCandidate,
    Inventory,
    SourceRoot,
    ensure_no_links,
    is_regular_file,
    safe_relative_path,
)

_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_INTERNAL_DATABASES = frozenset(
    {
        "source-store.sqlite3",
        "post-parse.sqlite3",
        "post-classification.sqlite3",
        "post-semantic-tasks.sqlite3",
        "post-curation.sqlite3",
        "post-episode-restores.sqlite3",
    }
)


def inventory_sources(roots: Iterable[SourceRoot]) -> Inventory:
    validated_roots = tuple(root.validated() for root in roots)
    if not validated_roots or len({root.alias for root in validated_roots}) != len(
        validated_roots
    ):
        raise BackupError("source_roots_required_or_alias_conflict")

    assets: dict[str, AssetCandidate] = {}
    databases: dict[str, DatabaseCandidate] = {}
    source_paths: set[Path] = set()

    for root in validated_roots:
        if root.role == "archive":
            _add_archive_root(root, assets, databases, source_paths, isolated=False)
        elif root.role == "isolated_archive":
            _add_archive_root(root, assets, databases, source_paths, isolated=True)
        elif root.role == "registry":
            _add_registry_root(root, assets, databases, source_paths)
        elif root.role == "internal_archive":
            _add_internal_root(root, assets, databases, source_paths)
        elif root.role == "novel":
            _add_novel_root(root, assets, databases, source_paths)

    ordered_assets = tuple(
        sorted(assets.values(), key=lambda item: item.backup_relative_path)
    )
    ordered_databases = tuple(
        sorted(databases.values(), key=lambda item: item.backup_relative_path)
    )
    return Inventory(
        roots=validated_roots,
        assets=ordered_assets,
        databases=ordered_databases,
        estimated_bytes=sum(item.size_bytes for item in ordered_assets),
    )


def _add_archive_root(
    root: SourceRoot,
    assets: dict[str, AssetCandidate],
    databases: dict[str, DatabaseCandidate],
    source_paths: set[Path],
    *,
    isolated: bool,
) -> None:
    if not root.path.is_dir():
        raise BackupError("archive_root_not_directory")
    if isolated:
        database_paths = tuple(
            path
            for path in _walk_files(root.path, prune_raw=True)
            if path.name == "archive.sqlite3"
        )
    else:
        candidates = [root.path / "archive.sqlite3"]
        for child in sorted(root.path.iterdir()):
            if child.is_symlink() or _is_junction(child):
                raise BackupError("source_tree_contains_link")
            if child.is_dir():
                candidates.append(child / "archive.sqlite3")
        selected: list[Path] = []
        for path in candidates:
            if path.is_symlink() or _is_junction(path):
                raise BackupError("source_tree_contains_link")
            if path.exists():
                if not is_regular_file(path):
                    raise BackupError("source_tree_contains_non_regular_file")
                selected.append(path)
        database_paths = tuple(selected)
    for path in database_paths:
        if path.name == "archive.sqlite3":
            _add_database_group(
                root,
                path,
                "isolated_archive_copy_database"
                if isolated
                else "legacy_archive_database",
                assets,
                databases,
                source_paths,
                include_raw=True,
            )


def _add_registry_root(
    root: SourceRoot,
    assets: dict[str, AssetCandidate],
    databases: dict[str, DatabaseCandidate],
    source_paths: set[Path],
) -> None:
    candidates: tuple[Path, ...]
    if root.path.is_file():
        candidates = (root.path,) if root.path.name == "registry.sqlite3" else ()
    else:
        candidates = tuple(
            path
            for path in (
                root.path / ".registry" / "registry.sqlite3",
                root.path / "registry.sqlite3",
            )
            if path.is_file()
        )
    if len(candidates) > 1:
        raise BackupError("multiple_registry_databases_in_root")
    for path in candidates:
        _add_database_group(
            root,
            path,
            "registry_database",
            assets,
            databases,
            source_paths,
            include_raw=False,
        )


def _add_internal_root(
    root: SourceRoot,
    assets: dict[str, AssetCandidate],
    databases: dict[str, DatabaseCandidate],
    source_paths: set[Path],
) -> None:
    if not root.path.is_dir():
        raise BackupError("internal_archive_root_not_directory")
    if root.path.name == "workspaces":
        search_root = root.path
    elif (root.path / "workspaces").is_dir():
        search_root = root.path / "workspaces"
    else:
        search_root = root.path

    workspace_databases: dict[Path, list[Path]] = {}
    for path in _walk_files(search_root):
        if path.name in _INTERNAL_DATABASES:
            workspace_databases.setdefault(path.parent, []).append(path)
    for workspace_path, paths in sorted(workspace_databases.items()):
        for path in sorted(paths):
            _add_database_group(
                root,
                path,
                "internal_archive_database",
                assets,
                databases,
                source_paths,
                include_raw=False,
                workspace_path=workspace_path,
            )
        raw_dir = workspace_path / "raw"
        if raw_dir.is_dir():
            workspace_relative = _relative(root.path, workspace_path)
            workspace_key = f"{root.alias}:{workspace_relative}"
            for raw_path in _walk_files(raw_dir):
                _add_asset(
                    root,
                    raw_path,
                    "raw_artifact",
                    workspace_key,
                    assets,
                    source_paths,
                )


def _add_novel_root(
    root: SourceRoot,
    assets: dict[str, AssetCandidate],
    databases: dict[str, DatabaseCandidate],
    source_paths: set[Path],
) -> None:
    if not root.path.is_dir():
        raise BackupError("novel_root_not_directory")
    story_paths = [path for path in _walk_files(root.path) if path.name == "story.db"]
    for path in story_paths:
        _add_database_group(
            root,
            path,
            "novel_story_database",
            assets,
            databases,
            source_paths,
            include_raw=False,
        )
        metadata = path.parent / "project.json"
        if metadata.is_file():
            _add_asset(
                root,
                metadata,
                "project_metadata",
                f"{root.alias}:{_relative(root.path, path.parent)}",
                assets,
                source_paths,
            )


def _add_database_group(
    root: SourceRoot,
    database_path: Path,
    kind: str,
    assets: dict[str, AssetCandidate],
    databases: dict[str, DatabaseCandidate],
    source_paths: set[Path],
    *,
    include_raw: bool,
    workspace_path: Path | None = None,
) -> None:
    selected_workspace = workspace_path or database_path.parent
    relative = _relative(root.path, database_path)
    if root.path.is_file() and selected_workspace == root.path.parent:
        workspace_relative = root.path.name
    else:
        workspace_relative = _relative(root.path, selected_workspace)
    workspace_key = f"{root.alias}:{workspace_relative}"
    database_asset = _add_asset(
        root,
        database_path,
        kind,
        workspace_key,
        assets,
        source_paths,
    )
    databases[database_asset.asset_id] = DatabaseCandidate(
        asset_id=database_asset.asset_id,
        root_role=root.role,
        root_alias=root.alias,
        source_path=database_path,
        source_relative_path=relative,
        backup_relative_path=database_asset.backup_relative_path,
        workspace_key=workspace_key,
        workspace_source_path=selected_workspace,
    )

    for suffix in _SQLITE_SIDECARS:
        sidecar = Path(f"{database_path}{suffix}")
        if sidecar.exists():
            _add_asset(
                root,
                sidecar,
                "sqlite_sidecar",
                workspace_key,
                assets,
                source_paths,
            )
    if include_raw:
        raw_dir = selected_workspace / "raw"
        if raw_dir.is_dir():
            for raw_path in _walk_files(raw_dir):
                _add_asset(
                    root,
                    raw_path,
                    "raw_artifact",
                    workspace_key,
                    assets,
                    source_paths,
                )


def _add_asset(
    root: SourceRoot,
    path: Path,
    kind: str,
    workspace_key: str,
    assets: dict[str, AssetCandidate],
    source_paths: set[Path],
) -> AssetCandidate:
    ensure_no_links(path)
    if not is_regular_file(path):
        raise BackupError("source_asset_not_regular_file")
    resolved = path.resolve(strict=True)
    if resolved in source_paths:
        raise BackupError("duplicate_source_asset_selected")
    source_paths.add(resolved)
    relative = _relative(root.path, path)
    destination_relative = safe_relative_path(f"{root.alias}/{relative}")
    asset_id = hashlib.sha256(
        f"{root.role}\0{root.alias}\0{relative}\0{kind}".encode()
    ).hexdigest()[:24]
    try:
        metadata = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise BackupError("source_asset_stat_failed") from exc
    candidate = AssetCandidate(
        asset_id=asset_id,
        root_role=root.role,
        root_alias=root.alias,
        source_path=path,
        source_relative_path=relative,
        backup_relative_path=destination_relative,
        kind=kind,
        workspace_key=workspace_key,
        size_bytes=metadata.st_size,
        source_mtime_ns=metadata.st_mtime_ns,
    )
    if destination_relative in {item.backup_relative_path for item in assets.values()}:
        raise BackupError("duplicate_destination_path")
    assets[destination_relative] = candidate
    return candidate


def _walk_files(root: Path, *, prune_raw: bool = False) -> tuple[Path, ...]:
    if not root.exists():
        return ()
    ensure_no_links(root)
    files: list[Path] = []
    for current, directory_names, file_names in os.walk(
        root, topdown=True, followlinks=False
    ):
        current_path = Path(current)
        directory_names.sort()
        file_names.sort()
        for directory_name in tuple(directory_names):
            child = current_path / directory_name
            if child.is_symlink() or _is_junction(child):
                raise BackupError("source_tree_contains_link")
            if prune_raw and directory_name == "raw":
                directory_names.remove(directory_name)
        for file_name in file_names:
            child = current_path / file_name
            if child.is_symlink() or _is_junction(child):
                raise BackupError("source_tree_contains_link")
            if not is_regular_file(child):
                raise BackupError("source_tree_contains_non_regular_file")
            files.append(child)
    return tuple(files)


def _relative(root: Path, path: Path) -> str:
    base = root.parent if root.is_file() else root
    try:
        relative = path.relative_to(base).as_posix()
    except ValueError as exc:
        raise BackupError("source_path_outside_selected_root") from exc
    return safe_relative_path(relative)


def _is_junction(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())
