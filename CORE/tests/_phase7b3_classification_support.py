"""Synthetic Phase 7-B3 legacy archive fixture helpers."""

from __future__ import annotations

import sqlite3
from textwrap import dedent


def add_classification_semantic_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        dedent(
            """
            CREATE TABLE author_identities (
                id INTEGER PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                label TEXT NOT NULL CHECK (length(trim(label)) > 0),
                configured_by TEXT NOT NULL CHECK (configured_by IN ('user', 'agent')),
                evidence TEXT NOT NULL CHECK (length(trim(evidence)) > 0),
                config_fingerprint TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (project_id, config_fingerprint)
            );
            CREATE TABLE match_runs (
                id INTEGER PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                article_parse_id INTEGER NOT NULL REFERENCES parse_records(id),
                candidate_parse_ids_json TEXT NOT NULL,
                rules_revision TEXT NOT NULL,
                input_fingerprint TEXT NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN ('succeeded', 'partial', 'failed')
                ),
                summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (project_id, input_fingerprint)
            );
            CREATE TABLE match_candidates (
                id INTEGER PRIMARY KEY,
                match_run_id INTEGER NOT NULL
                    REFERENCES match_runs(id) ON DELETE CASCADE,
                listed_post_id INTEGER NOT NULL REFERENCES listed_posts(id),
                post_observation_id INTEGER REFERENCES post_observations(id),
                mechanical_status TEXT NOT NULL CHECK (
                    mechanical_status IN (
                        'matched', 'ambiguous', 'unmatched', 'conflict'
                    )
                ),
                evidence_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (match_run_id, listed_post_id, post_observation_id)
            );
            CREATE TABLE classification_runs (
                id INTEGER PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                author_identity_id INTEGER NOT NULL REFERENCES author_identities(id),
                input_fingerprint TEXT NOT NULL,
                rules_version TEXT NOT NULL,
                article_coverage TEXT NOT NULL CHECK (
                    article_coverage IN ('complete', 'partial', 'unknown')
                ),
                original_thread_parse_ids_json TEXT NOT NULL,
                article_parse_ids_json TEXT NOT NULL,
                selected_match_run_ids_json TEXT NOT NULL,
                active_decisions_fingerprint TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('succeeded', 'partial')),
                summary_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (project_id, input_fingerprint)
            );
            CREATE TABLE classification_run_articles (
                id INTEGER PRIMARY KEY,
                classification_run_id INTEGER NOT NULL
                    REFERENCES classification_runs(id) ON DELETE CASCADE,
                article_parse_id INTEGER NOT NULL REFERENCES parse_records(id),
                match_run_id INTEGER NOT NULL REFERENCES match_runs(id),
                match_run_fingerprint TEXT NOT NULL,
                active_decisions_fingerprint TEXT NOT NULL,
                UNIQUE (classification_run_id, article_parse_id),
                UNIQUE (classification_run_id, match_run_id)
            );
            CREATE TABLE post_classifications (
                id INTEGER PRIMARY KEY,
                classification_run_id INTEGER NOT NULL
                    REFERENCES classification_runs(id) ON DELETE CASCADE,
                subject_key TEXT NOT NULL,
                post_id INTEGER REFERENCES posts(id),
                selected_observation_id INTEGER REFERENCES post_observations(id),
                actor_status TEXT NOT NULL CHECK (
                    actor_status IN ('target_author', 'other_author', 'unknown')
                ),
                actor_origin TEXT NOT NULL CHECK (
                    actor_origin IN ('deterministic', 'model', 'human', 'default')
                ),
                actor_reason TEXT NOT NULL,
                listing_status TEXT NOT NULL CHECK (
                    listing_status IN ('listed', 'not_listed', 'unknown')
                ),
                listing_origin TEXT NOT NULL CHECK (
                    listing_origin IN ('deterministic', 'model', 'human', 'default')
                ),
                listing_reason TEXT NOT NULL,
                work_belonging TEXT NOT NULL CHECK (
                    work_belonging IN ('target', 'other_work', 'unrelated', 'unknown')
                ),
                work_origin TEXT NOT NULL CHECK (
                    work_origin IN ('deterministic', 'model', 'human', 'default')
                ),
                work_reason TEXT NOT NULL,
                post_kind TEXT NOT NULL CHECK (
                    post_kind IN (
                        'main', 'title', 'bonus', 'correction', 'setting', 'notice',
                        'chat', 'reader', 'unknown'
                    )
                ),
                post_kind_origin TEXT NOT NULL CHECK (
                    post_kind_origin IN ('deterministic', 'model', 'human', 'default')
                ),
                kind_reason TEXT NOT NULL,
                acceptance TEXT NOT NULL CHECK (
                    acceptance IN ('included', 'excluded', 'pending')
                ),
                acceptance_origin TEXT NOT NULL CHECK (
                    acceptance_origin IN ('deterministic', 'model', 'human', 'default')
                ),
                acceptance_reason TEXT NOT NULL,
                hold_reason TEXT,
                evidence_json TEXT NOT NULL,
                UNIQUE (classification_run_id, subject_key)
            );
            CREATE TABLE classification_post_observations (
                classification_post_id INTEGER NOT NULL
                    REFERENCES post_classifications(id) ON DELETE CASCADE,
                post_observation_id INTEGER NOT NULL REFERENCES post_observations(id),
                role TEXT NOT NULL CHECK (
                    role IN ('selected', 'alternate', 'conflicting')
                ),
                selection_reason TEXT NOT NULL,
                PRIMARY KEY (classification_post_id, post_observation_id)
            );
            CREATE TABLE classification_listed_items (
                id INTEGER PRIMARY KEY,
                classification_run_id INTEGER NOT NULL
                    REFERENCES classification_runs(id) ON DELETE CASCADE,
                article_parse_id INTEGER NOT NULL REFERENCES parse_records(id),
                listed_post_id INTEGER NOT NULL REFERENCES listed_posts(id),
                listed_ordinal INTEGER NOT NULL CHECK (listed_ordinal > 0),
                match_run_id INTEGER NOT NULL REFERENCES match_runs(id),
                match_candidate_id INTEGER REFERENCES match_candidates(id),
                classification_post_id INTEGER REFERENCES post_classifications(id),
                original_post_id INTEGER REFERENCES posts(id),
                original_post_observation_id INTEGER REFERENCES post_observations(id),
                resolution_status TEXT NOT NULL CHECK (
                    resolution_status IN ('linked', 'held')
                ),
                reason_code TEXT NOT NULL,
                candidate_ids_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (classification_run_id, listed_post_id)
            );
            CREATE TABLE classification_listed_candidates (
                classification_listed_item_id INTEGER NOT NULL
                    REFERENCES classification_listed_items(id) ON DELETE CASCADE,
                match_candidate_id INTEGER NOT NULL REFERENCES match_candidates(id),
                classification_post_id INTEGER REFERENCES post_classifications(id),
                original_post_id INTEGER REFERENCES posts(id),
                original_post_observation_id INTEGER REFERENCES post_observations(id),
                mechanical_status TEXT NOT NULL CHECK (
                    mechanical_status IN (
                        'matched', 'ambiguous', 'unmatched', 'conflict'
                    )
                ),
                candidate_role TEXT NOT NULL CHECK (
                    candidate_role IN ('selected', 'alternative')
                ),
                active_decision TEXT CHECK (
                    active_decision IN ('adopt', 'reject', 'hold')
                ),
                evidence_conflict INTEGER NOT NULL CHECK (evidence_conflict IN (0, 1)),
                PRIMARY KEY (classification_listed_item_id, match_candidate_id)
            );
            CREATE TABLE semantic_tasks (
                id INTEGER PRIMARY KEY,
                classification_run_id INTEGER NOT NULL
                    REFERENCES classification_runs(id) ON DELETE CASCADE,
                classification_post_id INTEGER NOT NULL
                    REFERENCES post_classifications(id) ON DELETE CASCADE,
                task_fingerprint TEXT NOT NULL UNIQUE CHECK (
                    length(task_fingerprint) = 64
                    AND task_fingerprint NOT GLOB '*[^0-9a-f]*'
                ),
                agent_profile TEXT NOT NULL CHECK (
                    length(trim(agent_profile)) BETWEEN 1 AND 120
                ),
                rubric_version TEXT NOT NULL,
                task_contract_version TEXT NOT NULL,
                context_window INTEGER NOT NULL CHECK (context_window BETWEEN 0 AND 5),
                input_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (classification_run_id, classification_post_id, task_fingerprint)
            );
            CREATE TABLE semantic_task_context (
                semantic_task_id INTEGER NOT NULL
                    REFERENCES semantic_tasks(id) ON DELETE CASCADE,
                position INTEGER NOT NULL CHECK (position BETWEEN 0 AND 10),
                relation TEXT NOT NULL CHECK (
                    relation IN ('before', 'target', 'after')
                ),
                parse_id INTEGER NOT NULL REFERENCES parse_records(id),
                post_observation_id INTEGER NOT NULL REFERENCES post_observations(id),
                post_ordinal INTEGER NOT NULL CHECK (post_ordinal > 0),
                original_number INTEGER,
                body_state TEXT NOT NULL,
                body_sha256 TEXT NOT NULL CHECK (
                    length(body_sha256) = 64 AND body_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                body_utf8_bytes INTEGER NOT NULL CHECK (body_utf8_bytes >= 0),
                body_char_count INTEGER NOT NULL CHECK (body_char_count >= 0),
                metadata_json TEXT NOT NULL,
                PRIMARY KEY (semantic_task_id, position),
                UNIQUE (semantic_task_id, post_observation_id)
            );
            CREATE TABLE semantic_results (
                id INTEGER PRIMARY KEY,
                semantic_task_id INTEGER NOT NULL UNIQUE
                    REFERENCES semantic_tasks(id) ON DELETE CASCADE,
                task_fingerprint TEXT NOT NULL,
                result_fingerprint TEXT NOT NULL UNIQUE CHECK (
                    length(result_fingerprint) = 64
                    AND result_fingerprint NOT GLOB '*[^0-9a-f]*'
                ),
                work_belonging TEXT NOT NULL CHECK (
                    work_belonging IN ('target', 'other_work', 'unrelated', 'unknown')
                ),
                work_reason TEXT NOT NULL CHECK (
                    length(trim(work_reason)) BETWEEN 1 AND 1000
                ),
                post_kind TEXT NOT NULL CHECK (
                    post_kind IN (
                        'main', 'title', 'bonus', 'correction', 'setting', 'notice',
                        'chat', 'reader', 'unknown'
                    )
                ),
                kind_reason TEXT NOT NULL CHECK (
                    length(trim(kind_reason)) BETWEEN 1 AND 1000
                ),
                evidence_refs_json TEXT NOT NULL,
                confidence TEXT CHECK (
                    confidence IS NULL OR confidence IN ('high', 'medium', 'low')
                ),
                hold_reason TEXT,
                actor_label TEXT NOT NULL CHECK (
                    length(trim(actor_label)) BETWEEN 1 AND 120
                ),
                agent_profile TEXT NOT NULL CHECK (
                    length(trim(agent_profile)) BETWEEN 1 AND 120
                ),
                provider TEXT,
                model TEXT,
                rubric_version TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE curation_runs (
                id INTEGER PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                classification_run_id INTEGER NOT NULL
                    REFERENCES classification_runs(id)
            );
            CREATE TABLE curation_run_semantic_results (
                curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id),
                semantic_result_id INTEGER NOT NULL REFERENCES semantic_results(id),
                PRIMARY KEY (curation_run_id, semantic_result_id)
            );
            CREATE TABLE curation_seed_items (
                id INTEGER PRIMARY KEY,
                curation_run_id INTEGER NOT NULL REFERENCES curation_runs(id)
            );
            CREATE TABLE curation_seed_semantic_results (
                seed_item_id INTEGER NOT NULL REFERENCES curation_seed_items(id),
                semantic_result_id INTEGER NOT NULL REFERENCES semantic_results(id),
                PRIMARY KEY (seed_item_id, semantic_result_id)
            );
            CREATE TRIGGER semantic_tasks_immutable_update
                BEFORE UPDATE ON semantic_tasks
                BEGIN SELECT RAISE(ABORT, 'semantic tasks are immutable'); END;
            CREATE TRIGGER semantic_tasks_immutable_delete
                BEFORE DELETE ON semantic_tasks
                BEGIN SELECT RAISE(ABORT, 'semantic tasks are immutable'); END;
            CREATE TRIGGER semantic_task_context_immutable_update
                BEFORE UPDATE ON semantic_task_context
                BEGIN SELECT RAISE(ABORT, 'semantic task context is immutable'); END;
            CREATE TRIGGER semantic_task_context_immutable_delete
                BEFORE DELETE ON semantic_task_context
                BEGIN SELECT RAISE(ABORT, 'semantic task context is immutable'); END;
            CREATE TRIGGER semantic_results_immutable_update
                BEFORE UPDATE ON semantic_results
                BEGIN SELECT RAISE(ABORT, 'semantic results are immutable'); END;
            CREATE TRIGGER semantic_results_immutable_delete
                BEFORE DELETE ON semantic_results
                BEGIN SELECT RAISE(ABORT, 'semantic results are immutable'); END;
            """
        )
    )


def insert_classification_semantic_rows(
    connection: sqlite3.Connection, *, project_uuid: str, created_at: str
) -> None:
    connection.execute(
        "INSERT INTO author_identities VALUES (1, ?, 'fixture author', 'user', "
        "'fixture evidence', ?, ?)",
        (project_uuid, "a" * 64, created_at),
    )
    connection.execute(
        "INSERT INTO match_runs VALUES (1, ?, 4, '[2]', 'r1', ?, 'partial', '{}', ?)",
        (project_uuid, "b" * 64, created_at),
    )
    connection.execute(
        "INSERT INTO match_candidates VALUES "
        "(1, 1, 1, 1, 'matched', '{\"source\":\"fixture\"}', ?)",
        (created_at,),
    )
    connection.execute(
        "INSERT INTO classification_runs VALUES "
        "(1, ?, 1, ?, 'rules-v1', 'partial', '[2]', '[4]', '[1]', ?, "
        "'partial', '{}', ?)",
        (project_uuid, "c" * 64, "d" * 64, created_at),
    )
    connection.execute(
        "INSERT INTO classification_run_articles VALUES (1, 1, 4, 1, ?, ?)",
        ("e" * 64, "f" * 64),
    )
    connection.execute(
        """INSERT INTO post_classifications VALUES (
               1, 1, 'legacy-subject-1', NULL, 1,
               'target_author', 'human', 'old actor reason',
               'listed', 'deterministic', 'old listing reason',
               'target', 'model', 'old work reason',
               'main', 'model', 'old kind reason',
               'included', 'human', 'old acceptance reason',
               NULL, '{"legacy":true}'
           )"""
    )
    connection.execute(
        "INSERT INTO classification_post_observations VALUES "
        "(1, 1, 'selected', 'legacy selected observation')"
    )
    connection.execute(
        """INSERT INTO classification_listed_items VALUES (
               1, 1, 4, 1, 31, 1, 1, 1, 1, 1, 'linked',
               'legacy-resolution', '[1]', '{"source":"legacy"}', ?
           )""",
        (created_at,),
    )
    connection.execute(
        "INSERT INTO classification_listed_candidates VALUES "
        "(1, 1, 1, 1, 1, 'matched', 'selected', 'adopt', 0)"
    )
    connection.execute(
        """INSERT INTO semantic_tasks VALUES (
               1, 1, 1, ?, 'fixture-agent', 'rubric-v1', 'contract-v1',
               1, '{"prompt":"fixture"}', ?
           )""",
        ("1" * 64, created_at),
    )
    connection.execute(
        """INSERT INTO semantic_task_context VALUES (
               1, 0, 'target', 2, 1, 17, 42, 'present', ?, 9, 9,
               '{"context":"legacy"}'
           )""",
        ("2" * 64,),
    )
    connection.execute(
        """INSERT INTO semantic_results VALUES (
               1, 1, ?, ?, 'target', 'legacy work reason',
               'main', 'legacy kind reason', '[{"ref":"post:1"}]',
               NULL, NULL, 'legacy-actor', 'fixture-agent', NULL, NULL,
               'rubric-v1', ?
           )""",
        ("1" * 64, "3" * 64, created_at),
    )
    connection.execute("INSERT INTO curation_runs VALUES (1, ?, 1)", (project_uuid,))
    connection.execute("INSERT INTO curation_run_semantic_results VALUES (1, 1)")
    connection.execute("INSERT INTO curation_seed_items VALUES (1, 1)")
    connection.execute("INSERT INTO curation_seed_semantic_results VALUES (1, 1)")
