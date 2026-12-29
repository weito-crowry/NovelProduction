# TaskHub #969 Phase 5-A: Integrated Archive REST API

Status: implemented for independent review. This specification records the
FastAPI surface and the CORE operations it exposes. The approved integration
architecture and Phase 2/3/4 contracts remain the source of domain behavior.

## Boundary and ownership

FastAPI is the sole external access boundary for this phase. Routes resolve the
integrated project UUID through `IntegratedProjectRegistry`, then pass the
Registry-owned Novel slug, Archive workspace ID, and Archive project UUID to a
small application service and the existing CORE services. An Archive workspace
is opened only after `ArchiveReadOnlyGateway` confirms its path is under a
server-configured workspace root and its project UUID is present in that
workspace.

The HTTP API accepts no client-selected filesystem or database path. Local file
acquisition accepts a configured `source_root_index` and a relative path; the
route rejects rooted paths, drive names, dot segments, and NUL before calling
CORE with that server-owned root. HTTP and site discovery continue through the
CORE HTTP acquisition path, including its DNS/SSRF, redirect, and byte limits.
No route calls an LLM.

The internal B1 source store is workspace-scoped. Phase 5-A adds a nullable
`owner_project_uuid` column in schema v3 and writes the Registry Archive project
UUID on new captures. All project-scoped source and parse reads filter by that
UUID, including parse-run scope resolved through the source store. This keeps
two Archive projects in one workspace isolated. Existing CORE methods retain
their previous optional-scope behavior. Rows without an owner remain available
to existing unscoped CORE callers and are not returned by project-scoped REST
routes.

Project-scoped parse-run GETs open C1 `post-parse.sqlite3` and B1
`source-store.sqlite3` through separate read-only readers. C1 run pages are
scanned in fixed-size chunks and each distinct capture in a chunk is checked
through B1's scoped `get_capture`; application code preserves the C1 ordering,
filtered total, and requested offset without a cross-database SQL join or
unbounded `IN` query. A missing, foreign, or legacy ownerless capture is
excluded. GET readers reject unsupported B1 schema versions and never migrate
them; schema migration remains part of explicit initialization.

Before any mutating Novel-owned operation, the application service opens
`story.db` read-only and checks `works.slug` against the Registry Novel slug;
only a matching database is reopened through the existing migration-aware
writer path. This applies to source snapshot capture and adoption. The reader
and adoption transaction remain in CORE.

## Initialization and read-only behavior

`POST /initialize` is the only REST operation that initializes the internal
Archive stores. It creates/opens the B1 source store and initializes the B1
parse, C2A classification, C2B semantic-task, C3 curation, and D episode-restore
stores. B1 schema v2 to v3 ownership-column migration happens only on this
explicit operation. No production data migration or host configuration change
is performed by this phase.

Archive-backed source, parse, classification, semantic, curation, and restore
routes first check that the source store exists and has schema v3. An
uninitialized or pre-v3 internal store returns HTTP 409
`ARCHIVE_INITIALIZATION_REQUIRED`. Novel-owned source-snapshot list/detail,
content, and adoption routes use the already stored Novel copy and Registry
metadata without opening the Archive gateway or internal Archive store.

GET routes do not create directories or databases, migrate a schema, fetch a
URL, or otherwise initialize storage. Source acquisition, parsing, decisions,
restore creation, snapshot capture, and adoption are explicit POST operations.

## Common request and response contract

All JSON requests use Pydantic models with `strict=True` and `extra="forbid"`.
Their model names and field constraints below are also published in the
generated OpenAPI document at `/openapi.json` (interactive docs at `/docs`).

Most successful routes return:

```json
{
  "integrated_project_id": "<uuid>",
  "workspace_id": "<uuid>",
  "project_uuid": "<uuid>",
  "result": "<serialized CORE result>"
}
```

The `result` is the serialized CORE record, page, or `(total, items)` tuple.
Tuple results are JSON arrays `[total, items]`; paged curation and source
snapshot views that CORE defines as page objects retain their object shape.
Raw capture content uses `application/octet-stream` and is limited by the
existing CORE raw-artifact limit. Initialization returns the same Registry
identity fields plus `initialized_stores`.

Error mapping:

| HTTP | Error code | Meaning |
| --- | --- | --- |
| 400 | `VALIDATION_ERROR` | CORE input validation, unsafe relative path, or rejected HTTP target |
| 404 | `NOT_FOUND` | Unknown integrated project or resource; a resource owned by another project is indistinguishable from missing |
| 409 | `VERSION_CONFLICT` | Stale decision, draft, or expected revision |
| 409 | `ARCHIVE_INITIALIZATION_REQUIRED` | Explicit initialization or schema upgrade is required |
| 409 | `DEPENDENCY_CONFLICT` | Registry Novel slug and opened `story.db` work slug disagree |
| 422 | `VALIDATION_ERROR` | Strict request model, unknown field, type, or bound violation |
| 503 | `ARCHIVE_GATEWAY_UNAVAILABLE` / `BACKEND_UNAVAILABLE` | Registry/gateway or scoped store cannot be used |

The existing error envelope shape remains in use. Mutation retries preserve
CORE idempotency and revision checks; the API does not translate stale
`VERSION_CONFLICT` into a new conflict type.

## Route correspondence

Prefix for every route below:
`/api/v1/integrated-projects/{integrated_project_id}/archive`.
Successful JSON routes use `ArchiveResultResponse` unless noted. Request models
are the exact schema names in `API/src/novel_api/schemas/integrated_archive.py`.

### Initialization and source lifecycle (B1/B3)

| Method and path | Request | CORE contract |
| --- | --- | --- |
| `POST /initialize` | none | Explicitly initialize all six internal stores; `ArchiveInitializationResponse` |
| `GET /sources` | `limit`, `offset` | List sources owned by the Registry Archive project |
| `GET /sources/{source_id}` | UUID path | Read one project-owned source; foreign IDs are 404 |
| `GET /captures` | optional `source_id`, `limit`, `offset` | List project-owned captures |
| `GET /captures/{capture_id}` | integer path | Read capture metadata after project ownership check |
| `GET /captures/{capture_id}/raw` | integer path | Read verified raw bytes as `application/octet-stream` |
| `POST /sources/acquire-http` | `HttpAcquireRequest` | B3 guarded HTTP acquisition and B1 persist |
| `POST /sources/acquire-local` | `LocalAcquireRequest` | B1 local-file acquisition under configured root |
| `POST /sources/discover` | `SiteDiscoveryRequest` | Supported-site discovery and B3 guarded acquisition |
| `POST /captures/{capture_id}/parse` | `ParseCaptureRequest` | Parse one project-owned capture into B1 parse records |
| `GET /parse-runs` | `limit`, `offset` | List parse runs derived from project-owned captures |
| `GET /parse-runs/{run_id}` | `limit`, `offset`, `body_offset`, `body_chars` | Read a bounded parse-run page and body slices |

### Identity, matching, classification, and semantic tasks (C2A/C2B)

| Method and path | Request | CORE contract |
| --- | --- | --- |
| `POST /author-identities` | `AuthorIdentityCreateRequest` | Persist a project-owned author identity and aliases |
| `GET /author-identities` | `limit`, `offset` | List project-owned identities |
| `GET /author-identities/{identity_id}` | identity path | Read one project-owned identity |
| `POST /matching-runs` | `MatchingRunCreateRequest` | Validate parse-run ownership and persist matching result |
| `GET /matching-runs` | `limit`, `offset` | List project-owned matching runs |
| `GET /matching-runs/{run_id}` | run path | Read matching detail and candidates |
| `POST /classification-runs` | `ClassificationRunCreateRequest` | Validate identity/matching ownership and classify |
| `GET /classification-runs` | `limit`, `offset` | List project-owned classification runs |
| `GET /classification-runs/{run_id}` | run path | Read classification detail and posts |
| `POST /semantic-tasks` | `SemanticTaskCreateRequest` | Generate bounded external-agent tasks; no model call |
| `GET /semantic-tasks` | classification ID, `limit`, `offset` | List tasks in one project-owned classification run |
| `GET /semantic-tasks/{task_id}` | classification ID, `body_offset`, `body_chars` | Read one task with bounded context-body slices |
| `POST /semantic-results` | `SemanticResultsSubmitRequest` | Submit result records with task fingerprint and evidence validation |
| `GET /semantic-results` | classification ID, optional task ID, `limit`, `offset` | List results within one project-owned classification run |

### Curation, manual matching, restore, and NovelExport v1 (C3/D)

| Method and path | Request | CORE contract |
| --- | --- | --- |
| `POST /curations` | `CurationCreateRequest` | Create deterministic proposals from selected semantic results |
| `GET /curations` | `limit`, `offset` | List curation receipts for this Archive project |
| `GET /curations/{curation_id}` | curation path | Read one project-owned receipt |
| `GET /curations/{curation_id}/candidates` | `limit`, `offset` | Read bounded candidate page with current decisions |
| `GET /curations/{curation_id}/candidates/{subject_key}/history` | `limit`, `offset` | Read decision history for a candidate |
| `POST /curations/{curation_id}/decisions` | `CurationDecisionsApplyRequest` | Explicit, revision-pinned decisions; duplicate request is idempotent |
| `POST /curations/{curation_id}/manual-match-decisions` | `ManualMatchDecisionsApplyRequest` | Explicit manual listing-match overlay |
| `GET /curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}` | optional `manual_revision` | Read manual resolution at the current or pinned revision |
| `GET /curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}/history` | `limit`, `offset` | Read manual-match history |
| `POST /curations/{curation_id}/snapshots` | `CurationSnapshotCreateRequest` | Create immutable confirmed ordering snapshot |
| `GET /curations/{curation_id}/snapshots` | `limit`, `offset` | List immutable curation snapshots |
| `GET /curation-snapshots/{snapshot_id}` | integer path | Read one snapshot after project ownership check |
| `POST /episode-restores` | `EpisodeRestoreCreateRequest` | Create immutable D restore revision from pinned C3 inputs |
| `GET /episode-restores/{restore_id}` | required `revision` | Read restore revision metadata after owner check |
| `GET /episode-restores/{restore_id}/episodes/{episode_id}/page` | required `revision`; page parameters below | Read a bounded NovelExport v1 page |

### Novel-owned snapshot capture, read, and adoption (Phase 4)

| Method and path | Request | CORE contract |
| --- | --- | --- |
| `POST /source-snapshots` | `SourceSnapshotCaptureRequest` | Copy one pinned restore episode into the matching Novel DB |
| `GET /source-snapshots` | `limit`, `offset` | List snapshots owned by this integrated Novel project |
| `GET /source-snapshots/{snapshot_id}` | UUID path | Read snapshot metadata; content is omitted |
| `GET /source-snapshots/{snapshot_id}/content` | page parameters below | Read the stored snapshot through NovelExport v1 paging |
| `POST /source-snapshots/{snapshot_id}/adopt` | `SourceSnapshotAdoptRequest` | Explicit expected-draft/revision adoption in one Novel transaction |
| `GET /source-adoptions` | `limit`, `offset` | List adoption receipts for this integrated Novel project |

## Request model summary

| Model | Required fields and bounds |
| --- | --- |
| `HttpAcquireRequest` | `url`: 1–4096 characters |
| `LocalAcquireRequest` | `source_root_index`: 0–31; `relative_path`: 1–4096 characters |
| `SiteDiscoveryRequest` | 1–50 `seed_urls`; `max_targets`: 0–500, default 100 |
| `ParseCaptureRequest` | optional `encoding_override`, at most 80 characters |
| `AuthorIdentityCreateRequest` | label/configuration/evidence; up to 20 trip aliases and 20 cap aliases |
| `MatchingRunCreateRequest` | 1–50 thread parse IDs and 1–200 article parse IDs |
| `ClassificationRunCreateRequest` | identity ID, matching run ID, coverage enum |
| `SemanticTaskCreateRequest` | classification ID, 1–20 subjects, context window 0–5, agent profile |
| `SemanticResultsSubmitRequest` | classification ID and 1–20 fingerprinted results with evidence refs |
| `CurationCreateRequest` | classification ID and up to 200 task/result/revision selections |
| `CurationDecisionsApplyRequest` | expected revision, actor, 1–200 explicit operations |
| `ManualMatchDecisionsApplyRequest` | expected revision, human/agent actor, 1–200 operations |
| `CurationSnapshotCreateRequest` | expected revision and ordered subject keys |
| `EpisodeRestoreCreateRequest` | pinned curation/snapshot/revision plus explicit episodes and items |
| `SourceSnapshotCaptureRequest` | restore ID, positive restore revision, positive episode ID |
| `SourceSnapshotAdoptRequest` | episode, expected draft/revision, reason; optional HTML/metadata/source agent |

Nested enum values, hash formats, string bounds, and array maxima are declared
on the Pydantic models and appear in OpenAPI. Unknown fields are rejected.

## Paging and response bounds

- Source, capture, parse-run, identity, curation, and snapshot lists default to
  100 items, cap at 100, and accept offsets up to 1,000,000.
- Matching and classification lists cap at 20 items. Semantic task/result and
  curation snapshot lists cap at 50 items. Semantic lists require a
  classification run ID.
- Parse-run detail accepts up to 100 posts per page and at most 1,000 Unicode
  code points per post body slice. Semantic task context body slices cap at
  1,000 Unicode code points.
- Episode restore and Novel source-snapshot content use CORE NovelExport v1
  paging: at most 50 items and a requested UTF-8 byte budget from 1,024 through
  61,440 bytes (default 48,000). The cursor fields are `item_offset` and
  `body_offset`.
- Episode restore selections are explicitly submitted and validated as one
  request; export reads never return an unbounded body collection.

## Existing API and phase boundary

Existing `/api/v1/projects/...` routes and response envelopes are unchanged.
This phase exposes the integrated REST/Application Service only. MCP, CLI, and
WebUI work remains Phase 5-B/5-C. Real-data migration, production startup
configuration, and deployment work remain Phase 6 or later. No unrelated
refactor is included.

## Verification coverage

`API/tests/test_integrated_archive_api.py` drives a fixture-only chain through
HTTP acquisition (mock transport), parse, author identity, matching,
classification, semantic task/result, curation and manual-match history,
decisions, immutable snapshot, restore/export paging, Novel source snapshot,
and draft adoption. It also exercises project isolation, bad paths/inputs,
private URL rejection, stale revisions, explicit initialization, read-only
GET behavior, wrong `work.slug`, and response paging limits. Existing CORE/API
regression suites run with warnings promoted to errors. No real project data is
opened or modified.
