# TaskHub #915 Phase 2-C: Integrated Project API

## Scope

Expose the Phase 2-B `IntegratedProjectRegistryService` through a separate
FastAPI router at `/api/v1/integrated-projects`. Keep the existing
`/api/v1/projects` API, `ProjectRegistry`, story databases, project metadata,
and current MCP behavior unchanged. This phase adds no schema migration,
automatic registry initialization, production Archive adapter, delete or
rename operation, or client integration.

## Operations

| Method and path | Result |
| --- | --- |
| `GET /api/v1/integrated-projects` | List integrated project identities (200) |
| `GET /api/v1/integrated-projects/{integrated_project_id}` | Read one identity (200) |
| `POST /api/v1/integrated-projects` | Create or reuse an identity (201) |
| `POST /api/v1/integrated-projects/{integrated_project_id}/attach-novel` | Attach an existing Novel project (200) |
| `POST /api/v1/integrated-projects/{integrated_project_id}/attach-archive` | Attach an Archive project (200) |
| `POST /api/v1/integrated-projects/archive-workspaces/{workspace_id}/move` | Move a linked Archive workspace (200) |

Create accepts optional `novel_slug`, `archive_root_path`, and
`archive_project_uuid`. At least one reference is required; the two Archive
fields must be supplied together. Repeating the same create request returns
the same integrated project ID and keeps the create status at 201. A reference
already associated with a different identity requires an attach operation and
returns a conflict.

## Public data and Archive access

Integrated project responses contain only the integrated project UUID, Novel
slug, Archive workspace UUID, Archive project UUID, and creation/update
timestamps. They never contain an Archive root path or a filesystem root ID.
Archive root paths are accepted only in create, attach, and move request
bodies. Every external Archive check is delegated to the configured read-only
gateway.

The application default has no Archive gateway. Archive create, attach, and
move therefore return an `ARCHIVE_GATEWAY_UNAVAILABLE` error with status 503.
Tests may set `app.state.integrated_project_archive_gateway` to an explicit
fake implementation. There is no environment variable or default adapter for
an external Archive root.

The integrated registry must already have been initialized by an explicit
operations workflow. API service construction probes it through the existing
read-only registry API. An absent, uninitialized registry returns
`INTEGRATED_PROJECT_REGISTRY_UNAVAILABLE` with status 503; request handling
does not create or migrate the registry. Registry schema and unexpected
internal failures remain server errors.

## Error contract

Schema validation uses the standard `ErrorEnvelope` with HTTP 422. Service
input errors use 400; missing Novel, integrated identity, or Archive project
references use 404; conflicts, scope violations, disallowed roots, and
degraded Novel projects use 409. An unavailable Archive gateway or
uninitialized integrated registry uses 503. Unexpected exceptions are not
converted into success responses.

## Verification coverage

API tests cover Novel-only, Archive-only, and combined registration; list/get;
both attach operations; workspace move and identity retention; idempotent
create and duplicate-scope conflict; gateway unavailable and injected fake
gateway behavior; missing, invalid, and degraded references; root containment;
uninitialized-registry fail-closed behavior; the public response shape;
OpenAPI error schemas; and existing `/api/v1/projects` compatibility.
