"""Small old-schema curation fixture used by the Phase 7-B4 importer tests."""

from __future__ import annotations

import sqlite3

CURATION_TABLES = (
    "curation_runs",
    "curation_run_semantic_results",
    "curation_episodes",
    "curation_episode_articles",
    "curation_seed_items",
    "curation_seed_candidates",
    "curation_seed_semantic_results",
    "curation_items",
    "curation_item_spans",
    "curation_relations",
    "curation_author_overrides",
    "curation_revisions",
)

_DDL = (
    """CREATE TABLE curation_runs (
        id INTEGER PRIMARY KEY,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        classification_run_id INTEGER NOT NULL REFERENCES classification_runs(id),
        input_fingerprint TEXT NOT NULL CHECK (
            length(input_fingerprint) = 64 AND input_fingerprint NOT GLOB '*[^0-9a-f]*'
        ),
        rules_version TEXT NOT NULL,
        input_json TEXT NOT NULL,
        source_status TEXT NOT NULL CHECK (source_status IN ('succeeded', 'partial')),
        article_coverage TEXT NOT NULL CHECK (
            article_coverage IN ('complete', 'partial', 'unknown')
        ),
        summary_json TEXT NOT NULL,
        created_by TEXT NOT NULL CHECK (length(trim(created_by)) > 0),
        current_revision INTEGER NOT NULL DEFAULT 0 CHECK (current_revision >= 0),
        created_at TEXT NOT NULL,
        UNIQUE (project_id, input_fingerprint)
    )""",
    """CREATE TABLE curation_run_semantic_results (
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        semantic_result_id INTEGER NOT NULL REFERENCES semantic_results(id),
        PRIMARY KEY (curation_run_id, semantic_result_id)
    )""",
    """CREATE TABLE curation_episodes (
        id INTEGER PRIMARY KEY,
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        episode_key TEXT NOT NULL,
        title TEXT,
        episode_order INTEGER CHECK (episode_order IS NULL OR episode_order > 0),
        order_state TEXT NOT NULL CHECK (
            order_state IN ('confirmed', 'provisional', 'unknown')
        ),
        order_evidence_json TEXT NOT NULL,
        source_article_parse_id INTEGER REFERENCES parse_records(id),
        merged_into_episode_id INTEGER REFERENCES curation_episodes(id),
        created_revision INTEGER NOT NULL DEFAULT 0,
        updated_revision INTEGER NOT NULL DEFAULT 0,
        UNIQUE (curation_run_id, episode_key),
        UNIQUE (curation_run_id, episode_order)
    )""",
    """CREATE TABLE curation_episode_articles (
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        episode_id INTEGER NOT NULL REFERENCES curation_episodes(id) ON DELETE CASCADE,
        article_parse_id INTEGER NOT NULL REFERENCES parse_records(id),
        article_order INTEGER NOT NULL CHECK (article_order >= 0),
        order_state TEXT NOT NULL CHECK (
            order_state IN ('confirmed', 'provisional', 'unknown')
        ),
        order_evidence_json TEXT NOT NULL,
        updated_revision INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (episode_id, article_parse_id),
        UNIQUE (curation_run_id, article_parse_id)
    )""",
    """CREATE TABLE curation_seed_items (
        id INTEGER PRIMARY KEY,
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        seed_kind TEXT NOT NULL CHECK (seed_kind IN ('listed', 'unassigned', 'held')),
        eligibility TEXT NOT NULL CHECK (
            eligibility IN ('candidate', 'held', 'unknown')
        ),
        classification_post_id INTEGER REFERENCES post_classifications(id),
        article_parse_id INTEGER REFERENCES parse_records(id),
        listed_post_id INTEGER REFERENCES listed_posts(id),
        listed_ordinal INTEGER CHECK (listed_ordinal IS NULL OR listed_ordinal > 0),
        match_run_id INTEGER REFERENCES match_runs(id),
        match_candidate_id INTEGER REFERENCES match_candidates(id),
        resolution_status TEXT CHECK (
            resolution_status IS NULL OR resolution_status IN ('linked', 'held')
        ),
        reason_code TEXT,
        evidence_json TEXT NOT NULL,
        original_post_id INTEGER REFERENCES posts(id),
        post_observation_id INTEGER REFERENCES post_observations(id),
        post_parse_id INTEGER REFERENCES parse_records(id),
        post_ordinal INTEGER CHECK (post_ordinal IS NULL OR post_ordinal > 0),
        body_sha256 TEXT CHECK (
            body_sha256 IS NULL OR
            (length(body_sha256) = 64 AND body_sha256 NOT GLOB '*[^0-9a-f]*')
        ),
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL,
        CHECK (
            (seed_kind = 'listed' AND article_parse_id IS NOT NULL
             AND listed_post_id IS NOT NULL)
            OR (seed_kind != 'listed' AND listed_post_id IS NULL)
        )
    )""",
    """CREATE TABLE curation_seed_candidates (
        seed_item_id INTEGER NOT NULL REFERENCES
            curation_seed_items(id) ON DELETE CASCADE,
        match_candidate_id INTEGER NOT NULL REFERENCES match_candidates(id),
        classification_post_id INTEGER REFERENCES post_classifications(id),
        original_post_id INTEGER REFERENCES posts(id),
        post_observation_id INTEGER REFERENCES post_observations(id),
        mechanical_status TEXT NOT NULL CHECK (
            mechanical_status IN ('matched', 'ambiguous', 'unmatched', 'conflict')
        ),
        candidate_role TEXT NOT NULL CHECK (
            candidate_role IN ('selected', 'alternative')
        ),
        active_decision TEXT CHECK (
            active_decision IS NULL OR active_decision IN ('adopt', 'reject', 'hold')
        ),
        evidence_conflict INTEGER NOT NULL CHECK (evidence_conflict IN (0, 1)),
        evidence_json TEXT NOT NULL,
        PRIMARY KEY (seed_item_id, match_candidate_id)
    )""",
    """CREATE TABLE curation_seed_semantic_results (
        seed_item_id INTEGER NOT NULL REFERENCES
            curation_seed_items(id) ON DELETE CASCADE,
        semantic_result_id INTEGER NOT NULL REFERENCES semantic_results(id),
        PRIMARY KEY (seed_item_id, semantic_result_id)
    )""",
    """CREATE TABLE curation_items (
        id INTEGER PRIMARY KEY,
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        seed_item_id INTEGER REFERENCES curation_seed_items(id),
        classification_post_id INTEGER REFERENCES post_classifications(id),
        original_post_id INTEGER REFERENCES posts(id),
        post_observation_id INTEGER REFERENCES post_observations(id),
        post_parse_id INTEGER REFERENCES parse_records(id),
        post_ordinal INTEGER CHECK (post_ordinal IS NULL OR post_ordinal > 0),
        article_parse_id INTEGER REFERENCES parse_records(id),
        listed_post_id INTEGER REFERENCES listed_posts(id),
        listed_ordinal INTEGER CHECK (listed_ordinal IS NULL OR listed_ordinal > 0),
        match_run_id INTEGER REFERENCES match_runs(id),
        match_candidate_id INTEGER REFERENCES match_candidates(id),
        source_body_sha256 TEXT CHECK (
            source_body_sha256 IS NULL OR
            (length(source_body_sha256) = 64 AND
             source_body_sha256 NOT GLOB '*[^0-9a-f]*')
        ),
        episode_id INTEGER REFERENCES curation_episodes(id),
        section TEXT NOT NULL CHECK (section IN ('main', 'supplement', 'none')),
        role TEXT NOT NULL CHECK (
            role IN (
                'candidate', 'main', 'title', 'bonus', 'reference', 'correction',
                'setting', 'notice', 'chat', 'reader', 'duplicate', 'other',
                'unassigned'
            )
        ),
        acceptance TEXT NOT NULL CHECK (
            acceptance IN ('included', 'excluded', 'pending')
        ),
        item_order INTEGER NOT NULL CHECK (item_order >= 0),
        reason TEXT NOT NULL DEFAULT '',
        eligibility TEXT CHECK (
            eligibility IS NULL OR eligibility IN ('candidate', 'held', 'unknown')
        ),
        updated_revision INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        CHECK ((episode_id IS NULL AND section = 'none') OR episode_id IS NOT NULL)
    )""",
    """CREATE TABLE curation_item_spans (
        id INTEGER PRIMARY KEY,
        curation_item_id INTEGER NOT NULL REFERENCES
            curation_items(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL CHECK (ordinal > 0),
        start_cp INTEGER NOT NULL CHECK (start_cp >= 0),
        end_cp INTEGER NOT NULL CHECK (end_cp > start_cp),
        body_sha256 TEXT NOT NULL CHECK (
            length(body_sha256) = 64 AND body_sha256 NOT GLOB '*[^0-9a-f]*'
        ),
        UNIQUE (curation_item_id, ordinal)
    )""",
    """CREATE TABLE curation_relations (
        id INTEGER PRIMARY KEY,
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        source_item_id INTEGER NOT NULL REFERENCES curation_items(id),
        target_item_id INTEGER REFERENCES curation_items(id),
        target_episode_id INTEGER REFERENCES curation_episodes(id),
        relation_type TEXT NOT NULL CHECK (
            relation_type IN (
                'correction', 'supplement', 'duplicate', 'intro_reference'
            )
        ),
        status TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'rejected')),
        reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
        evidence_json TEXT NOT NULL,
        source_body_sha256 TEXT,
        target_body_sha256 TEXT,
        target_start_cp INTEGER,
        target_end_cp INTEGER,
        replacement_kind TEXT CHECK (
            replacement_kind IS NULL OR replacement_kind IN ('source_body', 'literal')
        ),
        replacement_text TEXT,
        created_revision INTEGER NOT NULL,
        updated_revision INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        CHECK (target_item_id IS NOT NULL OR target_episode_id IS NOT NULL),
        CHECK ((target_start_cp IS NULL AND target_end_cp IS NULL) OR
               (target_start_cp >= 0 AND target_end_cp > target_start_cp)),
        CHECK (
            relation_type = 'correction' OR status != 'applied'
            OR replacement_kind IS NULL
        )
    )""",
    """CREATE TABLE curation_author_overrides (
        id INTEGER PRIMARY KEY,
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        classification_post_id INTEGER NOT NULL REFERENCES post_classifications(id),
        original_post_id INTEGER NOT NULL REFERENCES posts(id),
        post_observation_id INTEGER NOT NULL REFERENCES post_observations(id),
        body_sha256 TEXT NOT NULL CHECK (
            length(body_sha256) = 64 AND body_sha256 NOT GLOB '*[^0-9a-f]*'
        ),
        actor_status TEXT NOT NULL CHECK (
            actor_status IN ('target_author', 'other_author', 'unknown')
        ),
        evidence_observation_ids_json TEXT NOT NULL,
        reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
        actor_label TEXT NOT NULL CHECK (length(trim(actor_label)) > 0),
        revision INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (curation_run_id, classification_post_id, revision)
    )""",
    """CREATE TABLE curation_revisions (
        id INTEGER PRIMARY KEY,
        curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL CHECK (revision > 0),
        base_revision INTEGER NOT NULL CHECK (base_revision >= 0),
        request_fingerprint TEXT NOT NULL CHECK (
            length(request_fingerprint) = 64 AND
            request_fingerprint NOT GLOB '*[^0-9a-f]*'
        ),
        actor_label TEXT NOT NULL CHECK (length(trim(actor_label)) > 0),
        operations_json TEXT NOT NULL,
        summary_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (curation_run_id, revision),
        UNIQUE (curation_run_id, request_fingerprint)
    )""",
    """CREATE TRIGGER curation_revisions_immutable_update
        BEFORE UPDATE ON curation_revisions
        BEGIN SELECT RAISE(ABORT, 'curation revisions are immutable'); END""",
    """CREATE TRIGGER curation_revisions_immutable_delete
        BEFORE DELETE ON curation_revisions
        BEGIN SELECT RAISE(ABORT, 'curation revisions are immutable'); END""",
)


def install_curation_schema(connection: sqlite3.Connection) -> None:
    for table in reversed(CURATION_TABLES):
        connection.execute(f'DROP TABLE IF EXISTS "{table}"')
    for statement in _DDL:
        connection.execute(statement)


def insert_curation_rows(connection: sqlite3.Connection, *, created_at: str) -> None:
    connection.execute(
        """INSERT INTO curation_runs VALUES (
               1, (SELECT id FROM projects LIMIT 1), 1, ?, 'rules-v1', '{"input":1}',
               'succeeded', 'partial', '{"summary":1}', 'fixture', 1, ?
           )""",
        ("a" * 64, created_at),
    )
    connection.execute("INSERT INTO curation_run_semantic_results VALUES (1, 1)")
    connection.executemany(
        """INSERT INTO curation_episodes (
               id, curation_run_id, episode_key, title, episode_order, order_state,
               order_evidence_json, source_article_parse_id, merged_into_episode_id,
               created_revision, updated_revision
           ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, 1, 1)""",
        (
            (1, "episode-1", "first", 1, "confirmed", '{"order":"source"}', 4, 2),
            (2, "episode-2", None, None, "unknown", '{"order":null}', None, None),
        ),
    )
    connection.execute(
        """INSERT INTO curation_episode_articles
           VALUES (1, 1, 4, 0, 'confirmed', '{"evidence":1}', 1)"""
    )
    connection.execute(
        """INSERT INTO curation_seed_items (
               id, curation_run_id, seed_kind, eligibility, classification_post_id,
               article_parse_id, listed_post_id, listed_ordinal, match_run_id,
               match_candidate_id, resolution_status, reason_code, evidence_json,
               original_post_id, post_observation_id, post_parse_id, post_ordinal,
               body_sha256, reason, created_at
           ) VALUES (1, 1, 'listed', 'candidate', 1, 4, 1, 1, 1, 1, 'linked',
                     'fixture', '{"seed":1}', 1, 1, 2, 1, ?, 'fixture seed', ?)""",
        ("b" * 64, created_at),
    )
    connection.execute(
        """INSERT INTO curation_seed_candidates
           VALUES (1, 1, 1, 1, 1, 'matched', 'selected', NULL, 0,
                   '{"candidate":1}')"""
    )
    connection.execute("INSERT INTO curation_seed_semantic_results VALUES (1, 1)")
    connection.execute(
        """INSERT INTO curation_items (
               id, curation_run_id, seed_item_id, classification_post_id,
               original_post_id,
               post_observation_id, post_parse_id, post_ordinal, article_parse_id,
               listed_post_id, listed_ordinal, match_run_id, match_candidate_id,
               source_body_sha256, episode_id, section, role, acceptance, item_order,
               reason, eligibility, updated_revision, created_at
           ) VALUES (
               1, 1, 1, 1, 1, 1, 2, 1, 4, 1, 1, 1, 1, ?, 1,
               'main', 'main', 'included', 0, 'fixture item', 'candidate', 1, ?
           )""",
        ("c" * 64, created_at),
    )
    connection.execute(
        "INSERT INTO curation_item_spans VALUES (1, 1, 1, 0, 5, ?)",
        ("d" * 64,),
    )
    connection.execute(
        """INSERT INTO curation_relations (
               id, curation_run_id, source_item_id, target_item_id, target_episode_id,
               relation_type, status, reason, evidence_json, source_body_sha256,
               target_body_sha256, target_start_cp, target_end_cp, replacement_kind,
               replacement_text, created_revision, updated_revision, created_at
           ) VALUES (
               1, 1, 1, NULL, 2, 'correction', 'pending', 'fixture relation',
               '{"relation":1}', ?, ?, 0, 5, 'literal', 'replacement', 1, 2, ?
           )""",
        ("c" * 64, "d" * 64, created_at),
    )
    connection.execute(
        """INSERT INTO curation_author_overrides VALUES (
               1, 1, 1, 1, 1, ?, 'target_author', '[1]', 'fixture override',
               'fixture actor', 1, ?
           )""",
        ("e" * 64, created_at),
    )
    connection.execute(
        """INSERT INTO curation_revisions VALUES (
               1, 1, 1, 0, ?, 'fixture actor', '{"operations":[{"op":"include"}]}',
               '{"summary":"fixture"}', ?
           )""",
        ("f" * 64, created_at),
    )


def add_full_curation_schema(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys = OFF")
    install_curation_schema(connection)
