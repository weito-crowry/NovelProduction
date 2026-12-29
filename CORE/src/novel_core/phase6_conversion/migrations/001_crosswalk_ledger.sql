PRAGMA foreign_keys = ON;

CREATE TABLE ledger_metadata (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    schema_version INTEGER NOT NULL CHECK (schema_version = 1),
    backup_set_id TEXT NOT NULL,
    source_manifest_sha256 TEXT NOT NULL,
    transform_version TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE operations (
    operation_id TEXT PRIMARY KEY,
    backup_set_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    archive_project_uuid TEXT NOT NULL,
    source_table TEXT NOT NULL,
    target_store TEXT NOT NULL,
    transform_version TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    source_row_count INTEGER NOT NULL CHECK (source_row_count >= 0),
    target_candidate_count INTEGER NOT NULL CHECK (target_candidate_count >= 0),
    projected_count INTEGER NOT NULL DEFAULT 0 CHECK (projected_count >= 0),
    unprojected_count INTEGER NOT NULL DEFAULT 0 CHECK (unprojected_count >= 0),
    status TEXT NOT NULL CHECK (status IN ('applying', 'complete', 'failed')),
    reason TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (
        backup_set_id, workspace_id, archive_project_uuid,
        source_table, target_store, transform_version
    )
);

CREATE TABLE row_crosswalk (
    workspace_id TEXT NOT NULL,
    archive_uuid TEXT NOT NULL,
    source_table TEXT NOT NULL,
    legacy_pk_json TEXT NOT NULL,
    operation_id TEXT NOT NULL REFERENCES operations(operation_id),
    target_store TEXT NOT NULL,
    target_key_json TEXT,
    transform_status TEXT NOT NULL CHECK (
        transform_status IN ('projected', 'unprojected_legacy_preserved')
    ),
    reason TEXT,
    source_hash TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count = 1),
    PRIMARY KEY (workspace_id, archive_uuid, source_table, legacy_pk_json)
);

CREATE INDEX row_crosswalk_operation_idx
    ON row_crosswalk (operation_id, transform_status);

PRAGMA user_version = 1;
