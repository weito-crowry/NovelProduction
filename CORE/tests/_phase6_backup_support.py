from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from novel_core.phase6_backup.models import SourceRoot


@dataclass(frozen=True, slots=True)
class BackupFixture:
    roots: tuple[SourceRoot, ...]
    archive_paths: tuple[Path, ...]
    archive_ids: tuple[str, ...]
    raw_paths: tuple[Path, ...]
    registry_path: Path
    story_path: Path
    project_metadata_path: Path
    project_slug: str
    expected_draft_rows: int
    migration_005_checksum: str


def make_fixture(
    base: Path,
    *,
    duplicate_archive_id: bool = False,
    missing_duplicate_raw: bool = False,
    tamper_raw: bool = False,
    invalid_draft_chain: bool = False,
    foreign_key_mismatch: bool = False,
) -> BackupFixture:
    archive_root = base / "archive-source"
    archive_root.mkdir(parents=True)
    first_id = str(uuid4())
    second_id = first_id if duplicate_archive_id else str(uuid4())
    archive_ids = (first_id, second_id)
    raw_paths: list[Path] = []
    archive_paths: list[Path] = []
    workspace_paths = (archive_root, archive_root / "workspace-two")
    for index, (workspace, project_id) in enumerate(
        zip(workspace_paths, archive_ids, strict=True)
    ):
        workspace.mkdir(parents=True, exist_ok=True)
        database = workspace / "archive.sqlite3"
        raw_directory = workspace / "raw"
        raw_directory.mkdir()
        payload = f"fixture archive artifact {index}".encode()
        digest = hashlib.sha256(payload).hexdigest()
        raw_path = raw_directory / f"{digest}.bin"
        if not (missing_duplicate_raw and index == 1):
            raw_path.write_bytes(b"tampered" if tamper_raw else payload)
            raw_paths.append(raw_path)
        _create_archive_database(
            database,
            project_id,
            digest,
            len(payload),
            f"raw/{digest}.bin",
            foreign_key_mismatch=foreign_key_mismatch and index == 0,
        )
        archive_paths.append(database)

    data_root = base / "novel-data"
    project_slug = "fixture-novel"
    project_dir = data_root / project_slug
    project_dir.mkdir(parents=True)
    story_path = project_dir / "story.db"
    migration_checksum = "fixture-005-checksum"
    _create_story_database(
        story_path,
        migration_checksum,
        invalid_chain=invalid_draft_chain,
    )
    project_metadata_path = project_dir / "project.json"
    project_metadata_path.write_text(
        json.dumps(
            {"project_id": project_slug, "status": "active"},
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    registry_path = data_root / ".registry" / "registry.sqlite3"
    registry_path.parent.mkdir()
    _create_registry_database(
        registry_path,
        (workspace_paths[0], workspace_paths[1]),
        archive_ids,
        project_slug,
    )
    roots = (
        SourceRoot("archive", "configured", archive_root),
        SourceRoot("registry", "registry", data_root),
        SourceRoot("novel", "novel", data_root),
    )
    return BackupFixture(
        roots=roots,
        archive_paths=tuple(archive_paths),
        archive_ids=archive_ids,
        raw_paths=tuple(raw_paths),
        registry_path=registry_path,
        story_path=story_path,
        project_metadata_path=project_metadata_path,
        project_slug=project_slug,
        expected_draft_rows=2,
        migration_005_checksum=migration_checksum,
    )


def make_evidence(roots: tuple[SourceRoot, ...]) -> dict[str, object]:
    return {
        "format_version": 1,
        "mode": "offline-writer-quiescence",
        "checked_at_utc": "2026-12-30T03:00:00Z",
        "source_root_aliases": sorted(root.alias for root in roots),
        "writers_stopped": True,
        "operator_attested": True,
        "verification_method": "all_writer_owners_confirmed_stopped",
    }


def snapshot_hashes(paths: tuple[Path, ...]) -> dict[Path, str]:
    return {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def migration_005_entry(path: Path) -> tuple[str, str]:
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT version, checksum FROM schema_migrations "
            "WHERE version='005_structured_drafts.sql'"
        ).fetchone()
        assert row is not None
        return str(row[0]), str(row[1])
    finally:
        connection.close()


def _create_archive_database(
    path: Path,
    project_id: str,
    digest: str,
    size_bytes: int,
    relative_path: str,
    *,
    foreign_key_mismatch: bool = False,
) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(
            "CREATE TABLE projects(id TEXT PRIMARY KEY);"
            "CREATE TABLE schema_migrations(version TEXT, checksum TEXT);"
            "CREATE TABLE raw_artifacts("
            "sha256 TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL, "
            "relative_path TEXT NOT NULL);"
            "CREATE TABLE artifact_uses("
            "artifact_sha256 TEXT REFERENCES raw_artifacts(sha256));"
        )
        connection.execute("INSERT INTO projects VALUES (?)", (project_id,))
        connection.execute(
            "INSERT INTO schema_migrations VALUES ('007_archive.sql', 'fixture-007')"
        )
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?)",
            (digest, size_bytes, relative_path),
        )
        if foreign_key_mismatch:
            connection.execute("INSERT INTO artifact_uses VALUES ('missing')")
        else:
            connection.execute("INSERT INTO artifact_uses VALUES (?)", (digest,))
        connection.execute("PRAGMA user_version = 7")
        connection.commit()
    finally:
        connection.close()


def _create_story_database(
    path: Path,
    checksum: str,
    *,
    invalid_chain: bool,
) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(
            "CREATE TABLE schema_migrations(version TEXT, checksum TEXT);"
            "CREATE TABLE works(id INTEGER PRIMARY KEY, slug TEXT NOT NULL);"
            "CREATE TABLE episodes("
            "id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL, UNIQUE(work_id, id));"
            "CREATE TABLE drafts("
            "id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL, "
            "episode_id INTEGER NOT NULL,"
            "revision INTEGER NOT NULL, parent_draft_id INTEGER, "
            "document_json TEXT NOT NULL,"
            "UNIQUE(episode_id, revision),"
            "UNIQUE(work_id, episode_id, id),"
            "FOREIGN KEY(work_id, episode_id) REFERENCES episodes(work_id, id),"
            "FOREIGN KEY(work_id, episode_id, parent_draft_id) "
            "REFERENCES drafts(work_id, episode_id, id));"
        )
        connection.execute("INSERT INTO works VALUES (1, 'fixture-work')")
        connection.execute("INSERT INTO episodes VALUES (7, 1)")
        for number in range(1, 10):
            version = (
                "005_structured_drafts.sql"
                if number == 5
                else f"{number:03d}_fixture.sql"
            )
            digest = checksum if number == 5 else f"fixture-{number:03d}"
            connection.execute(
                "INSERT INTO schema_migrations VALUES (?, ?)", (version, digest)
            )
        connection.execute("INSERT INTO drafts VALUES (1, 1, 7, 1, NULL, '{}')")
        second_revision = 3 if invalid_chain else 2
        connection.execute(
            "INSERT INTO drafts VALUES (2, 1, 7, ?, 1, '{}')", (second_revision,)
        )
        connection.commit()
    finally:
        connection.close()


def _create_registry_database(
    path: Path,
    workspace_paths: tuple[Path, Path],
    archive_ids: tuple[str, str],
    project_slug: str,
) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(
            "CREATE TABLE integrated_projects("
            "integrated_project_id TEXT PRIMARY KEY, created_at TEXT, updated_at TEXT);"
            "CREATE TABLE archive_workspaces("
            "workspace_id TEXT PRIMARY KEY, root_path TEXT UNIQUE);"
            "CREATE TABLE archive_project_links("
            "integrated_project_id TEXT PRIMARY KEY REFERENCES integrated_projects,"
            "workspace_id TEXT REFERENCES archive_workspaces, "
            "archive_project_uuid TEXT);"
            "CREATE TABLE novel_project_links("
            "integrated_project_id TEXT PRIMARY KEY REFERENCES integrated_projects,"
            "novel_slug TEXT UNIQUE);"
        )
        workspace_ids = (str(uuid4()), str(uuid4()))
        for index, workspace in enumerate(workspace_paths):
            connection.execute(
                "INSERT INTO archive_workspaces VALUES (?, ?)",
                (workspace_ids[index], str(workspace.resolve())),
            )
            integrated_id = str(uuid4())
            connection.execute(
                "INSERT INTO integrated_projects VALUES (?, 'created', 'updated')",
                (integrated_id,),
            )
            connection.execute(
                "INSERT INTO archive_project_links VALUES (?, ?, ?)",
                (integrated_id, workspace_ids[index], archive_ids[index]),
            )
        novel_integrated_id = str(uuid4())
        connection.execute(
            "INSERT INTO integrated_projects VALUES (?, 'created', 'updated')",
            (novel_integrated_id,),
        )
        connection.execute(
            "INSERT INTO novel_project_links VALUES (?, ?)",
            (novel_integrated_id, project_slug),
        )
        connection.execute("PRAGMA user_version = 1")
        connection.commit()
    finally:
        connection.close()
