# TaskHub #961 Phase 3-C3: curation decisions and snapshots

Status: CORE-only implementation contract.

## Inputs and scope

C3 reads one immutable C2-A `classification_run_id` and its `subject_key` values.
Optional C2-B inputs are selected explicitly as `(task_id, result_id, revision)`;
the selected task and result must belong to the same workspace, project, run, and
subject. The C3 store is `post-curation.sqlite3`, schema v1, and is created only
by `InternalArchiveCurationService.initialize`. C3 does not initialize or write
B1, C1, C2-A, or C2-B. No bodies are copied into the store.

Each C2-A subject is a curation candidate. Candidate membership, C2-A actor and
listing values, all C1 observation references, and any selected C2-B result
revision are retained in the C3 input snapshot. A semantic result creates a
separate proposal: target work plus target author may propose `adopt`, other or
unrelated work may propose `exclude`, and held or unknown evidence may propose
`hold`. Missing selected results propose `undecided`. These proposals never
change the explicit curation decision. Initial decision state is `undecided`.

## Curation decisions

Explicit candidate decisions are `adopt`, `exclude`, `hold`, and `undecided`.
They map to AAArchive curation acceptance as adopt→included, exclude→excluded,
undecided→pending; `hold` remains a distinct held state. C3 does not infer
episode, role, section, or body inclusion. Each non-empty decision batch uses
one expected global revision, validates all subject and C1 evidence references,
and appends immutable per-subject decisions atomically. The request fingerprint
makes an exact retry return its prior revision. Earlier decisions remain
readable and current state is the latest decision revision per subject.

## Manual listing reconciliation

C2-A listing membership and candidate ordinal are copied into C3 so manual
decisions can target only a candidate present in that exact listing. Manual
evidence must point to that C1 listing observation or one of the candidate's C1
observations. Manual match history is independent of curation acceptance and
uses AAArchive I3's exact `adopt`, `reject`, and `hold` values. The latest
decision for a listing candidate is active. Actor is `agent` or `human`, and a
non-empty reason is limited to 2,000 characters. Resolution preserves I4-A
priority:

1. Any active `hold` keeps the listing held.
2. Active `reject` removes that candidate from consideration.
3. Only one remaining mechanically `matched` candidate resolves the listing.
4. An active `adopt` can support the resolution only when it names that sole
   clean matched candidate. Multiple clean matches remain held.

C3 records this overlay without changing C2-A matching or classification data.

## Confirmed snapshots

Snapshot creation requires the current C3 revision and an explicit order listing
every currently adopted subject exactly once. A snapshot stores only adopted
subjects, with the chosen order, C1 observations, C2-A run/subject, selected
C2-B task/result revision, decision revision, reason, and evidence references.
Snapshots and their items are immutable. Snapshot counts preserve adopt, exclude,
hold, and undecided totals; `complete` is false while any hold or undecided
candidate remains, or when C2-A status is partial or article coverage is not
complete. A later curation revision cannot change an earlier snapshot.

## Differences from the referenced systems

- C2-A does not import AAArchive I3 `MatchDecision` history. C3 therefore stores
  a scoped, append-only manual overlay in its own DB and applies the same enum
  and active-decision priority when reading a listing resolution.
- AAArchive I5 stores `pending|included|excluded` alongside episode/role state.
  C3 stores four explicit decision states and does not perform episode or body
  projection; held candidates remain separately countable.
- C2-B result values remain immutable proposals and provenance. A C2-B result
  by itself never confirms adoption or exclusion.

## Verification

CORE tests cover every decision state, proposal separation, exact C2-B result
revision selection, manual candidate membership/evidence and decision priority,
idempotent retries, appended revisions, ordered immutable snapshots, partial
completeness counts, scope rejection, batch rollback, and unchanged upstream
database bytes. Existing C2-A and C2-B regressions remain in the requested CORE
suite.
