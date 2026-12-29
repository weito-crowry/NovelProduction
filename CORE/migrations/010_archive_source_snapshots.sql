CREATE TABLE archive_source_snapshots (
    snapshot_id TEXT PRIMARY KEY NOT NULL,
    integrated_project_id TEXT NOT NULL,
    novel_slug TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    archive_project_uuid TEXT NOT NULL,
    restore_id TEXT NOT NULL,
    restore_revision INTEGER NOT NULL CHECK (restore_revision >= 1),
    curation_id TEXT NOT NULL,
    curation_snapshot_id INTEGER NOT NULL CHECK (curation_snapshot_id >= 1),
    curation_revision INTEGER NOT NULL CHECK (curation_revision >= 1),
    curation_snapshot_fingerprint TEXT NOT NULL
        CHECK (length(curation_snapshot_fingerprint) = 64),
    manual_match_revision INTEGER NOT NULL CHECK (manual_match_revision >= 0),
    episode_id INTEGER NOT NULL CHECK (episode_id >= 1),
    fingerprint TEXT NOT NULL CHECK (length(fingerprint) = 64),
    source_hash TEXT NOT NULL CHECK (length(source_hash) = 64),
    effective_hash TEXT NOT NULL CHECK (length(effective_hash) = 64),
    completeness_json TEXT NOT NULL CHECK (json_valid(completeness_json)),
    locators_json TEXT NOT NULL CHECK (json_valid(locators_json)),
    content_json TEXT NOT NULL CHECK (json_valid(content_json)),
    created_at TEXT NOT NULL,
    UNIQUE (integrated_project_id, fingerprint),
    UNIQUE (integrated_project_id, snapshot_id)
);

CREATE INDEX idx_archive_source_snapshots_restore
    ON archive_source_snapshots(integrated_project_id, restore_id, restore_revision);

CREATE TRIGGER archive_source_snapshots_append_only_update
BEFORE UPDATE ON archive_source_snapshots
BEGIN
    SELECT RAISE(ABORT, 'source snapshots are append-only');
END;

CREATE TRIGGER archive_source_snapshots_append_only_delete
BEFORE DELETE ON archive_source_snapshots
BEGIN
    SELECT RAISE(ABORT, 'source snapshots are append-only');
END;

CREATE TABLE archive_source_adoptions (
    adoption_id TEXT PRIMARY KEY NOT NULL,
    integrated_project_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    work_id INTEGER NOT NULL,
    episode_id INTEGER NOT NULL,
    expected_draft_id INTEGER NOT NULL,
    expected_revision INTEGER NOT NULL CHECK (expected_revision >= 1),
    draft_id INTEGER NOT NULL,
    draft_revision INTEGER NOT NULL CHECK (draft_revision >= 1),
    reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 1000),
    text_changed INTEGER NOT NULL CHECK (text_changed IN (0, 1)),
    created_at TEXT NOT NULL,
    FOREIGN KEY (integrated_project_id, snapshot_id)
        REFERENCES archive_source_snapshots(integrated_project_id, snapshot_id)
        ON DELETE RESTRICT,
    FOREIGN KEY (work_id, episode_id, expected_draft_id)
        REFERENCES drafts(work_id, episode_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (work_id, episode_id, draft_id)
        REFERENCES drafts(work_id, episode_id, id) ON DELETE RESTRICT
);

CREATE INDEX idx_archive_source_adoptions_snapshot
    ON archive_source_adoptions(integrated_project_id, snapshot_id, created_at);

CREATE TRIGGER archive_source_adoptions_append_only_update
BEFORE UPDATE ON archive_source_adoptions
BEGIN
    SELECT RAISE(ABORT, 'source adoptions are append-only');
END;

CREATE TRIGGER archive_source_adoptions_append_only_delete
BEFORE DELETE ON archive_source_adoptions
BEGIN
    SELECT RAISE(ABORT, 'source adoptions are append-only');
END;
