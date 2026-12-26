# NovelProduction Integrated Registry Phase 2-B Specification

Date: 2026-12-26
Status: Approved implementation specification for TaskHub #913
Depends on: Phase 2-A Registry persistence at `2b669a2978b845bb9755578fabd9c2f88aa6d0fb`

## Scope

Add an API-owned service boundary above CORE's `IntegratedProjectRegistry`.
The service validates references through their owning read-only boundary and
then makes one Registry database transaction. It does not write to Archive or
Novel databases. It adds no API route, MCP tool, CLI, GUI, runtime setting,
service restart, data migration, or AAArchive source copy.

## Novel reference validation

Use the existing API `ProjectRegistry.resolve_path(slug)` and `get(slug)`.
This retains its slug, directory, symlink, and `story.db` checks and reads the
project health through the existing read-only database path. A project with
`health="ok"` can be registered whether its status is `active` or `archived`.
Reject missing projects and `health="degraded"` projects with service domain
errors. Do not edit `ProjectRegistry` for this phase.

## Archive read-only gateway

Define a small `Protocol` with one operation that resolves
`(requested_path, archive_project_uuid)` to the canonical Archive workspace
path and the exact existing UUID. The gateway contract requires the existing
AAArchive allowed-root containment check and read-only `Workspace` validation;
it must reject missing workspaces/projects and symlink escapes. It must not
create, migrate, or write an Archive workspace. Its shape is replaceable by
the internal Archive service in Phase 3. Phase 2-B supplies no production
adapter and does not copy AAArchive code. A missing gateway rejects every
Archive register, attach, and move request before Registry mutation.

Only the canonical path and Archive UUID are passed to CORE. Runtime `root_id`
is never persisted. CORE continues to validate path form and owns no Archive
filesystem checks.

## Operations and atomicity

- `register_project` accepts an existing Novel slug, an Archive path/UUID pair,
  or both. A partial Archive pair or an empty request is a scope error.
- `attach_novel` and `attach_archive` explicitly add one missing side to an
  existing integrated identity. Repeating the same attachment is idempotent.
- Exact repeated registration is idempotent. A request that would add a
  missing side during registration requires the explicit attach operation.
  References already owned by different identities are a conflict.
- Archive workspace moves keep the stable Registry `workspace_id`. Before
  moving, resolve every Archive UUID already linked to that workspace under
  the requested path and require them to resolve to the same canonical
  workspace. Reject an unlinked/missing workspace, unauthorized path, missing
  UUID, or path claimed by another Registry workspace.
- Perform all Novel and Archive validation before Registry writes. CORE
  provides combined Archive path/workspace/link operations so each successful
  or failed service mutation uses one Registry transaction. Any transaction
  failure rolls back workspace and project-link changes together.
- Map invalid input, missing/unhealthy references, unavailable gateway,
  registration-scope violations, missing integrated identities, and reference
  conflicts to explicit service domain errors.

## Verification

Use temporary Registry data roots, temporary Novel projects, and a fake
Archive gateway. Cover allowed and disallowed roots, symlink escape, missing
workspace/project/UUID, archived and degraded Novel policies, Archive-only,
Novel-only and combined registration, both explicit attach directions,
idempotency, collisions, scope errors, gateway-unset rejection, failure
atomicity, stable workspace identity after a verified move, and existing
ProjectRegistry behavior. Assert that no `root_id` value or column is stored.
