# TaskHub #954 Phase 3-C2-A 投稿照合・決定論的分類

Status: implemented in \`CORE\`; TaskHub #954 review pending after PR creation.

## Scope

This phase reads immutable C1 \`post-parse.sqlite3\` runs and writes an explicit
\`post-classification.sqlite3\` schema v1 in the same internal workspace. The B1
source store and C1 parse store are read-only inputs. No API/MCP/UI endpoint,
semantic task/result, curation, episode reconstruction, index parser, or real
data import is included.

\`project_uuid\` is the Archive project UUID used by the selected capture
provenance. A known capture project must match it. Captures without Archive
project provenance can be selected under the caller's explicit project scope.
Parse run references are resolved only inside the opened internal workspace.
Author identities and matching runs are also project-scoped; a classification
cannot reference an identity or matching run from another project.

## AAArchive correspondence

Reference inspected: AAArchive commit
\`2aa764fedbebaa4f09f4d67be94deeb6acb89481\`, I4-A author classification and I3
matching code, tests, and \`docs/i4-author-classification-design.md\`.

| AAArchive contract | NovelProduction C2-A representation |
| --- | --- |
| I3 \`match_posts\`, \`i3-match-3\` | \`MATCH_RULES_VERSION\`: number, exact/normalized body, and datetime+trip/UID indexes; exact metadata evidence and conflicts; qualified candidate statuses \`matched\`, \`ambiguous\`, \`conflict\`, or \`unmatched\`. |
| I4-A author identity | Immutable \`author_identities\` config fingerprint with up to 20 exact trip/cap aliases, configured-by, and evidence. Cap aliases retain the Shitaraba provider/board scope and exact formal name ending in \`★\`. Aliases are compared as supplied; UID alone never identifies the target author. |
| I4-A observation grouping by thread and stable post ID | C1 has no workspace-global post ID. A unique original number is grouped only inside the same complete thread identity. Missing numbers and any number duplicated in a selected parse remain distinct \`(parse_run_id, post_ordinal)\` subjects. |
| I4-A candidate evidence and resolution | Matching snapshot stores each article post, its number/body-state/candidate-count evidence, each candidate, representative C1 reference, full per-observation evidence, status, and reason. Only one clean qualified candidate links an occurrence; ambiguity, conflict, missing stable number, or multiple qualified candidates remains held. |
| I4-A duplicate article listings | Each article \`(parse_run_id, post_ordinal)\` is a separate listing occurrence, including repeated links to one original subject. |
| I4-A actor classification | Exact trip alias => \`target_author\`; non-empty unaliased trip => \`other_author\`; conflicting/missing trip => \`unknown\`, with exact scoped cap aliases supported. UID is not an author identity. |
| I4-A listing coverage | A linked occurrence is \`listed\`. Unresolved candidate references stay \`unknown\`. \`not_listed\` requires \`article_coverage=complete\`, no unresolved reference for that subject, and every selected article parse to have succeeded. |
| I4-A immutable fingerprinted classification run | Matching and classification run IDs are SHA-256 fingerprints of explicit project/workspace, C1 run IDs, identity config, coverage, and rule version. Identical inputs reuse a run; changed inputs create another run and preserve prior snapshots. |
| I4-A work/kind/acceptance defaults | Per this phase's approved scope, \`work_belonging=unknown\`, \`post_kind=unknown\`, and \`acceptance=pending\`. No semantic meaning is inferred. |

The C2-A database uses normalized snapshot/reference tables and foreign keys
among its own rows. C1 run and ordinal references are checked before the
snapshot transaction and retained verbatim; no C1 or B1 schema is changed.

## Differences and not-yet-ported behavior

- AAArchive I4-A runs over an existing archive project database and its stable
  post identity/MatchRun decision history. C2-A runs over C1 parse observations
  and therefore uses thread identity plus original number where unique; missing
  or duplicate numbers remain observation-scoped.
- C2-A creates mechanical match snapshots from selected C1 thread/article runs.
  It does not create or edit I3 human \`adopt\`, \`reject\`, or \`hold\` decisions.
  The selected occurrence records the deterministic unique-clean match reason.
- AAArchive I4-A mechanically sets work belonging to \`target\` for a target
  author post listed in an article. The approved C2-A rule keeps this axis
  \`unknown\` pending later work.
- AAArchive I4-A schema v4 migration, MCP tools, paged post detail, CLI, and
  semantic I4-B/I5 features are not migrated here.

## Verification cases

CORE fixtures cover exact trip and cap aliases, other and unknown authors,
UID-only identity, candidate evidence and ambiguity, distinct thread identities
with equal numbers, duplicate and missing original numbers, duplicate listing
occurrences, complete and partial/unknown coverage, known foreign project and
workspace references, idempotent and changed inputs, old run retention, and
transaction rollback. A readback check confirms B1/C1 database bytes do not
change and C2 reports \`PRAGMA user_version=1\`.
