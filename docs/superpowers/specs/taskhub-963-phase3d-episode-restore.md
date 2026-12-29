# TaskHub #963 Phase 3-D: episode restore and NovelExport v1 compatibility

Status: CORE-only implementation contract.

## Source and output mapping

| AAArchive contract | NovelProduction CORE implementation | Preserved behavior |
| --- | --- | --- |
| C3 confirmed snapshot and its ordered adopted subjects | `EpisodeRestorePlan.snapshot_id` plus `EpisodeDefinition.subject_keys` | The plan must cover every adopted subject once, and flattening the episode groups must equal the immutable snapshot order. |
| C1 thread observations retained by C3 | `EpisodeItemSelection.observation` | The chosen parse run and post ordinal must belong to the selected C3 subject. The choice is stored with the restore revision. |
| C1 article/listing evidence and C3 manual-match overlay | `EpisodeArticleSelection` and `manual_match_revision` | Listing evidence is explicit. Resolution reads the pinned manual revision and must link to a subject in the same episode. Later overlay decisions do not change a stored restore. |
| AAArchive episode boundary and order | `EpisodeDefinition.episode_key`, `subject_keys`, `episode_order`, `order_state` | Boundaries and order are explicit. Snapshot subject order is retained across boundaries; unknown order remains marked unknown. |
| AAArchive episode title | `EpisodeDefinition.title` and `title_state` | A title is supplied or explicitly undecided. No title is inferred from an article or post. |
| AAArchive item role, section, acceptance, and reason | `EpisodeItemSelection.role`, `section`, `body_inclusion`, `reason` | Values are validated against the AAArchive enums. Body text is included only from the selected C1 observation; no synthesis or missing-body substitution occurs. |
| AAArchive body projection and source provenance | NovelExport v1 item `source` and `body` fields | C1 whitespace and line breaks are preserved. A present empty body, missing body, deleted body, exclusion, and undecided inclusion remain distinguishable. |
| NovelExport v1 episode document | `episode_document()` and `encode_episode()` | Existing v1 field names and document shape are emitted. JSON is UTF-8, `ensure_ascii=False`, two-space indented, with a final newline. |
| NovelExport v1 bounded episode page | `episode_page()` | Main items then supplement items retain their existing order; body offsets count Unicode code points. Default byte budget is 48,000; accepted budgets are 1,024 through 61,440 bytes. |

## Snapshot completeness

The restore carries C3 `source_status`, `article_coverage`, snapshot completeness,
and adopt/exclude/hold/undecided counts. The existing v1 `completeness` fields
`source_status` and `article_coverage` keep their meanings. Additional restore
completeness fields report snapshot state and unresolved restore choices so a
partial C3 snapshot or an undecided title/order/body is not presented as complete.
Episode item counts cover the adopted snapshot subjects represented by the
episode; C3-wide decision counts remain separately available in
`completeness.snapshot_counts`.

## Persistence and read boundary

The service reads B1/C1/C2-A/C2-B/C3 using the existing read-only readers. It
does not initialize or write those stores. Restores are written to the dedicated
`post-episode-restores.sqlite3` schema v1. Each input fingerprint is unique per
restore: an exact retry returns the stored revision, while changed choices append
an immutable revision in one transaction. Update and delete triggers reject
revision mutation.

Manual listing resolution accepts an optional fixed `manual_revision` on the
C3 read path. Omitting it preserves current-resolution behavior for existing
callers. Restore plans always provide a concrete revision, including revision
zero, so historical resolution can be reproduced.

## Differences and unported scope

- NovelExport v1 body correction spans and relation records are not recreated;
  C3 does not contain AAArchive I5 correction data. A selected body is exported
  unchanged as one source span with matching source/effective hashes and no
  relations.
- AAArchive's numeric database row IDs are not copied across stores. C3 subject
  ordinals and C1 parse-run/post references provide source provenance instead.
- The CORE projection returns a document, encoded bytes, or bounded page in
  memory. It does not write arbitrary files, create an export directory or
  manifest, or adopt text into a Novel draft.
- API routes, MCP, CLI, UI, LLM calls, production data migration, and external
  file export remain outside this phase.

## Verification coverage

CORE tests cover episode boundaries and snapshot order, titles, role/section/body
choices, preserved whitespace and newlines, duplicate observation selection,
missing/deleted/empty bodies, pinned historical manual-match resolution, partial
snapshot propagation, idempotent and immutable revisions, scope rejection,
transaction rollback, unchanged upstream databases, NovelExport v1 fixture
parity, and the 60 KiB page byte boundary.
