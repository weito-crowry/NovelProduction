# TaskHub #973 Phase 5-B: Integrated Archive MCP and CLI

Status: implementation submitted for independent review.

## Boundary and compatibility

FastAPI remains the only runtime data-access boundary. The 51 new MCP tools
and `novel-archive` commands use the existing `MCP` HTTP client and the fixed
Phase 5-A REST routes below. They do not import CORE/API, open SQLite, use a
direct fallback, select a project implicitly, or accept an arbitrary request
path. Every Archive operation and Registry detail/mutation requires the
integrated project UUID. Registry list and Novel-only create do not address an
existing project.

Request objects are passed without field filtering or coercion except for
`integrated_project_create_novel`. That Novel-only client operation allows
exactly `{"novel_slug": <nonblank string>}` and rejects other fields, including
Archive path or project fields, before transport. All other Phase 5-A Pydantic
request models remain strict (`strict=True`, `extra="forbid"`) and return the
canonical validation errors. MCP tool schemas require the project UUID and any
route path/body/query object that the REST operation requires. The static route
manifest rejects unknown path keys and query keys before transport. API CAS,
idempotency, partial status, scope rejection, timeout, and API error codes pass
through the existing MCP/CLI JSON error envelope.

## Route, MCP tool, and CLI command correspondence

`path` and `query` columns list the fields accepted by the tool/CLI. `body`
names the Phase 5-A strict request model. CLI commands accept `--path-params-json`,
`--query-json`, and either `--body-json` or `--body-file` as listed. Commands
without one of those fields do not accept it.

| MCP tool | CLI command | REST method and path | Required/accepted inputs |
| --- | --- | --- | --- |
| `integrated_projects_list` | `novel-archive integrated-projects-list` | `GET /api/v1/integrated-projects` | ID=-; path=-; query=-; body=- |
| `integrated_project_get` | `novel-archive integrated-project-get` | `GET /api/v1/integrated-projects/{integrated_project_id}` | ID=integrated_project_id; path=-; query=-; body=- |
| `integrated_project_create_novel` | `novel-archive integrated-project-create-novel` | `POST /api/v1/integrated-projects` | ID=-; path=-; query=-; body=`IntegratedProjectCreateRequest`, client allowlist=`{"novel_slug": <nonblank string>}` |
| `integrated_project_attach_novel` | `novel-archive integrated-project-attach-novel` | `POST /api/v1/integrated-projects/{integrated_project_id}/attach-novel` | ID=integrated_project_id; path=-; query=-; body=`IntegratedProjectAttachNovelRequest` |
| `archive_initialize` | `novel-archive archive-initialize` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/initialize` | ID=integrated_project_id; path=-; query=-; body=- |
| `archive_sources_list` | `novel-archive archive-sources-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/sources` | ID=integrated_project_id; query=limit, offset |
| `archive_source_get` | `novel-archive archive-source-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/sources/{source_id}` | ID=integrated_project_id; path=source_id |
| `archive_captures_list` | `novel-archive archive-captures-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/captures` | ID=integrated_project_id; query=source_id, limit, offset |
| `archive_capture_get` | `novel-archive archive-capture-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/captures/{capture_id}` | ID=integrated_project_id; path=capture_id |
| `archive_capture_raw` | `novel-archive archive-capture-raw` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/captures/{capture_id}/raw` | ID=integrated_project_id; path=capture_id |
| `archive_source_acquire_http` | `novel-archive archive-source-acquire-http` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/sources/acquire-http` | ID=integrated_project_id; body=`HttpAcquireRequest` |
| `archive_source_acquire_local` | `novel-archive archive-source-acquire-local` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/sources/acquire-local` | ID=integrated_project_id; body=`LocalAcquireRequest` |
| `archive_sources_discover` | `novel-archive archive-sources-discover` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/sources/discover` | ID=integrated_project_id; body=`SiteDiscoveryRequest` |
| `archive_capture_parse` | `novel-archive archive-capture-parse` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/captures/{capture_id}/parse` | ID=integrated_project_id; path=capture_id; body=`ParseCaptureRequest` |
| `archive_parse_runs_list` | `novel-archive archive-parse-runs-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/parse-runs` | ID=integrated_project_id; query=limit, offset |
| `archive_parse_run_get` | `novel-archive archive-parse-run-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/parse-runs/{run_id}` | ID=integrated_project_id; path=run_id; query=limit, offset, body_offset, body_chars |
| `archive_author_identity_create` | `novel-archive archive-author-identity-create` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/author-identities` | ID=integrated_project_id; body=`AuthorIdentityCreateRequest` |
| `archive_author_identities_list` | `novel-archive archive-author-identities-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/author-identities` | ID=integrated_project_id; query=limit, offset |
| `archive_author_identity_get` | `novel-archive archive-author-identity-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/author-identities/{identity_id}` | ID=integrated_project_id; path=identity_id |
| `archive_matching_run_create` | `novel-archive archive-matching-run-create` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/matching-runs` | ID=integrated_project_id; body=`MatchingRunCreateRequest` |
| `archive_matching_runs_list` | `novel-archive archive-matching-runs-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/matching-runs` | ID=integrated_project_id; query=limit, offset |
| `archive_matching_run_get` | `novel-archive archive-matching-run-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/matching-runs/{run_id}` | ID=integrated_project_id; path=run_id |
| `archive_classification_run_create` | `novel-archive archive-classification-run-create` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/classification-runs` | ID=integrated_project_id; body=`ClassificationRunCreateRequest` |
| `archive_classification_runs_list` | `novel-archive archive-classification-runs-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/classification-runs` | ID=integrated_project_id; query=limit, offset |
| `archive_classification_run_get` | `novel-archive archive-classification-run-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/classification-runs/{run_id}` | ID=integrated_project_id; path=run_id |
| `archive_semantic_tasks_create` | `novel-archive archive-semantic-tasks-create` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/semantic-tasks` | ID=integrated_project_id; body=`SemanticTaskCreateRequest` |
| `archive_semantic_tasks_list` | `novel-archive archive-semantic-tasks-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/semantic-tasks` | ID=integrated_project_id; query=classification_run_id (required), limit, offset |
| `archive_semantic_task_get` | `novel-archive archive-semantic-task-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/semantic-tasks/{task_id}` | ID=integrated_project_id; path=task_id; query=classification_run_id (required), body_offset, body_chars |
| `archive_semantic_results_submit` | `novel-archive archive-semantic-results-submit` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/semantic-results` | ID=integrated_project_id; body=`SemanticResultsSubmitRequest` |
| `archive_semantic_results_list` | `novel-archive archive-semantic-results-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/semantic-results` | ID=integrated_project_id; query=classification_run_id (required), task_id, limit, offset |
| `archive_curation_create` | `novel-archive archive-curation-create` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/curations` | ID=integrated_project_id; body=`CurationCreateRequest` |
| `archive_curations_list` | `novel-archive archive-curations-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curations` | ID=integrated_project_id; query=limit, offset |
| `archive_curation_get` | `novel-archive archive-curation-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}` | ID=integrated_project_id; path=curation_id |
| `archive_curation_candidates_list` | `novel-archive archive-curation-candidates-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/candidates` | ID=integrated_project_id; path=curation_id; query=limit, offset |
| `archive_curation_candidate_history` | `novel-archive archive-curation-candidate-history` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/candidates/{subject_key}/history` | ID=integrated_project_id; path=curation_id, subject_key; query=limit, offset |
| `archive_curation_decisions_apply` | `novel-archive archive-curation-decisions-apply` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/decisions` | ID=integrated_project_id; path=curation_id; body=`CurationDecisionsApplyRequest` |
| `archive_manual_match_decisions_apply` | `novel-archive archive-manual-match-decisions-apply` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/manual-match-decisions` | ID=integrated_project_id; path=curation_id; body=`ManualMatchDecisionsApplyRequest` |
| `archive_manual_match_resolution_get` | `novel-archive archive-manual-match-resolution-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}` | ID=integrated_project_id; path=curation_id, article_parse_run_id, article_post_ordinal; query=manual_revision |
| `archive_manual_match_history` | `novel-archive archive-manual-match-history` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}/history` | ID=integrated_project_id; path=curation_id, article_parse_run_id, article_post_ordinal; query=limit, offset |
| `archive_curation_snapshot_create` | `novel-archive archive-curation-snapshot-create` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/snapshots` | ID=integrated_project_id; path=curation_id; body=`CurationSnapshotCreateRequest` |
| `archive_curation_snapshots_list` | `novel-archive archive-curation-snapshots-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curations/{curation_id}/snapshots` | ID=integrated_project_id; path=curation_id; query=limit, offset |
| `archive_curation_snapshot_get` | `novel-archive archive-curation-snapshot-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/curation-snapshots/{snapshot_id}` | ID=integrated_project_id; path=snapshot_id |
| `archive_episode_restore_create` | `novel-archive archive-episode-restore-create` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/episode-restores` | ID=integrated_project_id; body=`EpisodeRestoreCreateRequest` |
| `archive_episode_restore_get` | `novel-archive archive-episode-restore-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/episode-restores/{restore_id}` | ID=integrated_project_id; path=restore_id; query=revision (required) |
| `archive_episode_export_page` | `novel-archive archive-episode-export-page` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/episode-restores/{restore_id}/episodes/{episode_id}/page` | ID=integrated_project_id; path=restore_id, episode_id; query=revision (required), item_offset, body_offset, item_limit, byte_budget |
| `archive_source_snapshot_capture` | `novel-archive archive-source-snapshot-capture` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/source-snapshots` | ID=integrated_project_id; body=`SourceSnapshotCaptureRequest` |
| `archive_source_snapshots_list` | `novel-archive archive-source-snapshots-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/source-snapshots` | ID=integrated_project_id; query=limit, offset |
| `archive_source_snapshot_content_page` | `novel-archive archive-source-snapshot-content-page` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/source-snapshots/{snapshot_id}/content` | ID=integrated_project_id; path=snapshot_id; query=item_offset, body_offset, item_limit, byte_budget |
| `archive_source_snapshot_get` | `novel-archive archive-source-snapshot-get` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/source-snapshots/{snapshot_id}` | ID=integrated_project_id; path=snapshot_id |
| `archive_source_snapshot_adopt` | `novel-archive archive-source-snapshot-adopt` | `POST /api/v1/integrated-projects/{integrated_project_id}/archive/source-snapshots/{snapshot_id}/adopt` | ID=integrated_project_id; path=snapshot_id; body=`SourceSnapshotAdoptRequest` |
| `archive_source_adoptions_list` | `novel-archive archive-source-adoptions-list` | `GET /api/v1/integrated-projects/{integrated_project_id}/archive/source-adoptions` | ID=integrated_project_id; query=limit, offset |

## Outputs and errors

For project-scoped JSON routes, MCP and CLI return the existing adapter shape:

```json
{
  "ok": true,
  "project_id": "<integrated project UUID>",
  "data": {
    "integrated_project_id": "<integrated project UUID>",
    "workspace_id": "<Archive workspace UUID>",
    "project_uuid": "<Archive project UUID>",
    "result": "<REST result>"
  }
}
```

Registry list/create results use `{ "ok": true, "data": <REST response> }`.
`archive_capture_raw` encodes bytes as base64 under `data.result`, with an
explicit byte length. API error envelopes retain their `code`, `message`, and
`details`; foreign-project resources remain `NOT_FOUND`. Backend connection
and timeout failures return `BACKEND_UNAVAILABLE` without transport details.
The CLI writes one JSON object to stdout and exits 0 for success, 1 for API or
backend errors, and 2 for invalid command/input.

Every REST page is requested once. No list page or NovelExport page is fetched
again or concatenated. REST limits remain those from Phase 5-A: list bounds,
100 posts and 1,000 body code points per parse page, 1,000 code points per
semantic task body slice, and NovelExport v1 at up to 50 items with a 1,024 to
61,440 byte requested budget. The MCP adapter counts the structured result,
the corresponding text form, and 512 bytes of protocol envelope allowance
against the total 60 KiB response budget. Oversized results return
`RESPONSE_TOO_LARGE` with a smaller-page instruction; there is no silent
truncation. Large raw capture output returns that error in MCP and remains
available through the CLI.

## Registry and unexposed routes

The clients expose Registry list/get, Novel-only create, and attach-Novel.
Archive create, attach-Archive, and workspace-move remain unexposed. Their
existing REST request contracts require an `archive_root_path`. Exposing that
field would let a caller choose a server filesystem path, which this phase
explicitly forbids. Phase 5-B makes no REST contract change to replace that
field; the operations are recorded as unported.

Existing MCP tool names and outputs are unchanged. `novel-api` startup and the
current API runtime settings remain unchanged. No WebUI, production setting,
real-data migration, LLM direct call, or unrelated refactor is included.

## Verification

Tests cover the tool/command/REST manifest, exact method/path/query/body,
strict REST error propagation, CAS errors, cross-project rejection, timeout
and API-unavailable behavior, partial results, single-page reads, raw capture
encoding, response size, and the existing project/MCP client regressions. The
Phase 5-A API fixture chain remains the representative acquisition, parse,
identity/matching/classification, semantic, curation, restore, snapshot, and
adoption acceptance path. Repository boundary checks assert no direct CORE,
SQLite, or API fallback from MCP.
