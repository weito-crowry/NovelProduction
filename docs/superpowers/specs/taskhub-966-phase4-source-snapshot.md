# TaskHub #966 Phase 4: immutable source snapshots and draft adoption

Status: Phase 4 implementation specification

## Scope and ownership

Phase 4 copies a pinned Phase 3-D episode document into the Novel project's
`story.db`. Archive remains a read-only source. Novel owns the copied content,
its canonical fingerprint, hashes, and adoption history. No runtime route,
MCP tool, CLI command, or UI is added in this phase.

The implementation uses three independent owners:

| Data | Owner and read/write boundary |
| --- | --- |
| Integrated identity and link mapping | `IntegratedProjectRegistry`; read to validate one integrated UUID, Novel slug, stable Archive workspace ID, and Archive project UUID |
| Episode restore revision | Phase 3-D Archive restore service; the selected revision is read through its read-only store connection |
| Source snapshot and adoption record | Novel project's existing `story.db`; migration `010_archive_source_snapshots.sql` adds both tables |
| Draft revisions | Existing Novel draft repository and `DraftService` contract |

There is no SQL connection across these databases and no cross-database join.
Registry and Archive reads finish before the snapshot is committed to the Novel
database. Adoption reads the Registry mapping, then uses one Novel database
transaction for the adoption record and any explicit draft revision.

## Phase 2 and Phase 3-D mapping

| Existing contract | Phase 4 use |
| --- | --- |
| Phase 2 Registry integrated UUID | Stored with each snapshot and adoption; the entry must name the requested Novel slug and the same Archive references |
| Phase 2 stable `workspace_id` and Archive project UUID | Compared with the workspace and project identity returned by the pinned restore revision; both are stored in the Novel snapshot |
| Phase 3-D restore ID and revision | Identifies the exact immutable episode restore input being copied |
| Phase 3-D curation ID, snapshot ID, revision, snapshot fingerprint | Stored with the copied episode so the C3 lineage can be read without Archive |
| Phase 3-D manual match revision | Stored with the snapshot and preserved in article locator metadata |
| Phase 3-D NovelExport v1 episode document | The full selected episode document is copied, including structure, article metadata, item locators, body segments, diagnostics, and completeness |
| Phase 3-D observation and post locators | Copied per item: parse ID, ordinal, observation ID, original post number, and item ID where present |
| Phase 3-D source/effective body hashes | Stored in the full content document and combined into snapshot-level source and effective hashes |

The selected episode is retained as a full document. Partial completeness and
undecided or missing content remain visible in the copied `completeness`, item,
and diagnostic data. Capture does not synthesize or edit Novel prose.

## Snapshot persistence contract

`archive_source_snapshots` stores the integrated UUID, Novel slug, stable Archive
references, restore and curation lineage, manual-match revision, source episode
ID, canonical fingerprint, source/effective hashes, completeness, locators,
full episode JSON, and creation time. This content is sufficient to reopen the
snapshot after its Archive database is removed or unavailable.

The fingerprint is SHA-256 over canonical JSON containing the ownership scope,
pinned source lineage, selected episode content, locators, completeness, and
the two aggregate hashes. Exact retries in one integrated project return the
existing row. Any changed source content or lineage yields a new fingerprint
and a new row. Update and delete triggers reject mutations to stored snapshots.

The snapshot does not contain live foreign keys to Registry or Archive. Those
databases have separate owners and may be unavailable after capture. The
integrated UUID plus copied stable source references preserve the scope and
provenance needed for later reads.

## Explicit adoption contract

An adoption names one saved snapshot, integrated UUID, Novel slug, target Novel
episode, expected current draft ID and revision, and a non-empty reason. The
Registry entry must still map that integrated UUID to the requested Novel slug
and the snapshot's Archive workspace/project. A stale or mismatched target
returns the existing `VERSION_CONFLICT` behavior.

With no HTML or metadata input, adoption writes only an immutable source
adoption record pointing to the current draft revision. It leaves the draft
body and revision chain unchanged. If the caller supplies explicit HTML or
metadata updates, the existing `DraftService` revision rules append a new
revision. The adoption row and new draft revision commit together in the same
Novel transaction; either both are saved or neither is saved. The record keeps
the selected snapshot, expected draft identity, resulting draft identity,
reason, and whether the document content changed.

## Migration and compatibility

Migration 010 is additive. It adds snapshot and adoption tables, indexes, and
append-only triggers without modifying or rerunning migration 005. Existing
draft tables and service/API input or response shapes stay unchanged. The
transaction-aware `DraftService` method is used only by explicit source
adoption; the existing `save_draft` path keeps its transaction and behavior.

Migration tests use temporary databases only. No real project database is
migrated as part of Phase 4.

## Not implemented in Phase 4

- FastAPI routes, MCP tools, CLI commands, or UI flows for capture and adoption
- LLM generation or implicit conversion of source text into a Novel draft
- Production or real-data migration and deployment
- Cross-database SQL, distributed transactions, or an external archive write
- Broader archive export, correction, or unrelated draft refactoring

These remain in later phases: external publication in Phase 5 and real-data
migration/rehearsal in Phase 6.

## Verification coverage

CORE tests cover full content and provenance capture, hashes and partial
completeness, exact-input idempotency, Registry scope rejection, reading a
snapshot after the Archive database is unavailable, upstream read-only behavior,
new source revision isolation, explicit adoption, unchanged draft history,
expected-revision conflict, atomic rollback, and additive migration with
existing draft history preserved. Existing CORE and API regression suites cover
compatibility.
