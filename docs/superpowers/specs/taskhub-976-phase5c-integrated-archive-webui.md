# TaskHub #976 Phase 5-C: Integrated Archive WebUI

Status: implementation submitted for independent review.

## Route and project scope

The Archive flow is available at
`/projects/:projectId/archive?integrated_project_id=<uuid>`. The existing
Novel project remains the authoring target. The user explicitly selects a
Registry integrated-project UUID; the page reads the Registry detail and the
current Novel work. Archive requests remain available for the selected Registry
project. The target episode/draft selector is enabled when the registered Novel
slug matches the current Novel route. No Registry selection is inferred from
the current Novel project.

Every Archive request uses the selected integrated-project UUID in the fixed
Phase 5-A REST route family. The client uses the existing WebUI `apiRequest`
fetch layer. The React page does not open SQLite, CORE, or server filesystem
paths. Registry create, attach-Archive, and workspace-move are not exposed.
Local acquisition sends only `source_root_index` and `relative_path`.

## User flow and REST correspondence

| UI stage | Explicit actions | Phase 5-A REST route family |
| --- | --- | --- |
| Registry and sources | Select project, initialize, acquire HTTP/local, discover supported site sources, page sources/captures, parse a capture | `GET /integrated-projects`, `GET /integrated-projects/{id}`, `POST .../archive/initialize`, `.../sources*`, `.../captures*`, `.../parse-runs*` |
| Identity and classification | Create author identity, create matching run from selected parse-run IDs, create/read classification with `complete`, `partial`, or `unknown` article coverage | `.../author-identities*`, `.../matching-runs*`, `.../classification-runs*` |
| External review | Create and page semantic tasks, read bounded task-body slices, submit and read externally prepared results with evidence refs | `.../semantic-tasks*`, `.../semantic-results*` |
| Curation | Create curation from explicit result revisions; page candidates and history; apply explicit `adopt`, `exclude`, `hold`, or `undecided` decisions; write/read manual-match history; create/read immutable ordered snapshots | `.../curations*`, `.../manual-matches*`, `.../curation-snapshots*` |
| Restore and preview | Submit explicit episode/article/item selections pinned to curation snapshot and manual-match revision; read the restore and one NovelExport v1 page at a time | `.../episode-restores*` |
| Novel source and adoption | Capture/read/page a Novel-owned source snapshot, select an episode in the matching Novel project, read its current draft identity, and explicitly adopt the source snapshot | `.../source-snapshots*`, `.../source-adoptions` and the existing Novel draft read route |

The UI keeps the selected UUID, curation expected revision, manual-match
expected revision, curation snapshot ID, restore ID/revision, source-snapshot
ID, and target draft ID/revision in screen state. Curation receipt
`current_revision` and `manual_revision` hydrate their matching fields;
manual-decision receipt `revision` updates only manual-match state. Manual
decision requests use the manual revision, while curation decisions and
snapshot creation use the current curation revision. Selection and multi-record request
payloads use strict REST-shaped fields. API response JSON is retained intact so
`partial`, `unknown`, `hold`, `undecided`, and `evidence_refs` remain visible.

## Paging and explicit writes

Lists use bounded Phase 5-A limits. Parse posts and semantic task body slices
show their post/body offsets and request one bounded REST page per action.
NovelExport and source-snapshot preview send the server cursor fields
`item_offset` and `body_offset`; no UI operation concatenates all pages.
Initialization, acquisition, parse, identity/matching/classification, semantic
submission, curation, decisions, snapshots, restore, snapshot capture, and
adoption each require an explicit user action. GETs never initialize stores.

Snapshot adoption without an HTML or metadata checkbox sends neither field.
After the adoption receipt the page reads the latest draft and confirms whether
its document and revision remained the same. HTML is sent only after the user
checks the explicit HTML-change control. `metadata_updates` is sent only after
its separate explicit control is checked.

## Errors and conflict behavior

`VALIDATION_ERROR`, `NOT_FOUND`, `ARCHIVE_INITIALIZATION_REQUIRED`,
`DEPENDENCY_CONFLICT`, `ARCHIVE_GATEWAY_UNAVAILABLE`, `BACKEND_UNAVAILABLE`,
and `VERSION_CONFLICT` remain the REST error codes shown by the shared client.
The page shows HTTP status, code, message, and details. On
`VERSION_CONFLICT`, it never retries a write. A user-triggered refresh reads the
curation receipt and synchronizes both independent revision fields, or reads the
target draft state; the user must review it before another action.

## Acceptance coverage

The UI unit/API mock tests assert project scoping and exact method/path/body,
bounded page query values, strict invalid JSON input handling, partial/unknown
and evidence rendering, hold/undecided controls, domain error display, and
manual conflict refresh without a second POST. A mocked flow covers source
acquisition through parse, classification, curation, restore, source snapshot,
and adoption. Snapshot-only adoption is verified against the draft read; the
explicit HTML branch verifies a new draft revision. Existing routing,
project, Style Analysis, manuscript, and editor tests remain in the WebUI test
suite.

Playwright acceptance uses the repository's local fixture server and an
intercepted integrated Archive REST surface. It verifies project selection,
bounded source/restore pages, conflict refresh, and that snapshot-only adoption
does not issue a draft write. The local fixture server has no integrated
Archive/AAArchive project data; this phase does not run against real data or
fetch a live source site. A real-browser dogfood run is optional where the
browser/API fixture is available.

## Unimplemented scope

Registry create, attach-Archive, and workspace-move require a server absolute
`archive_root_path`; they remain unavailable in this phase. Real-data migration,
production configuration, runtime service restart, direct LLM calls, and MCP
changes remain outside the UI phase. Raw capture bytes are not rendered by the
page; captures are listed and parsed through the bounded REST workflow.
