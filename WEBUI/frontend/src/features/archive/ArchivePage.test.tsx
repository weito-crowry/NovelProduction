import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DraftDocumentRead } from "../../api/types";
import { ArchivePage } from "./ArchivePage";

const integratedId = "11111111-1111-4111-8111-111111111111";
const project = {
  integrated_project_id: integratedId,
  novel_slug: "novel-slug",
  archive_workspace_id: "22222222-2222-4222-8222-222222222222",
  archive_project_uuid: "33333333-3333-4333-8333-333333333333",
  created_at: "2026-12-29T00:00:00Z",
  updated_at: "2026-12-29T00:00:00Z",
};

function response(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}

function archiveResult(result: unknown) {
  return response({ integrated_project_id: integratedId, workspace_id: project.archive_workspace_id, project_uuid: project.archive_project_uuid, result });
}

function projectEnvelope(data: unknown) {
  return response({ project_id: "novel-project", data });
}

function baseFetch(pathname: string, init?: RequestInit): Response | null {
  if (pathname === "/api/v1/integrated-projects") return response({ projects: [project] });
  if (pathname === `/api/v1/integrated-projects/${integratedId}`) return response(project);
  if (pathname === "/api/v1/projects/novel-project/work") return projectEnvelope({ slug: "novel-slug", working_title: "Fixture" });
  if (pathname === "/api/v1/projects/novel-project/views/outline") return projectEnvelope({ chapters: [{ chapter: { id: 1, title: "Chapter" }, episodes: [{ episode: { id: 7, title: "Episode 7" }, scenes: [] }] }] });
  if (pathname.endsWith("/archive/initialize") && init?.method === "POST") return archiveResult({ initialized_stores: ["source-store.sqlite3"] });
  return null;
}

function renderPage(fetchMock: typeof fetch) {
  vi.stubGlobal("fetch", fetchMock);
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter([
    { path: "/projects/:projectId/archive", element: <ArchivePage /> },
  ], { initialEntries: ["/projects/novel-project/archive"] });
  return render(<QueryClientProvider client={queryClient}><RouterProvider router={router} /></QueryClientProvider>);
}

async function selectProject(user: ReturnType<typeof userEvent.setup>) {
  const select = await screen.findByRole("combobox", { name: "Registry統合projectを選択" });
  await screen.findByRole("option", { name: /novel-slug/ });
  await user.selectOptions(select, integratedId);
  await screen.findByText(/Archive project UUID/);
  await screen.findByText(/すべてのArchive操作は選択中のproject UUID/);
}

afterEach(() => vi.unstubAllGlobals());

describe("ArchivePage", () => {
  it("requires explicit Registry selection and posts initialization only when requested", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => baseFetch(new URL(String(input), "http://test").pathname, init) ?? response({ error: { code: "NOT_FOUND", message: "Not found" } }, 404));
    renderPage(fetchMock as typeof fetch);
    const user = userEvent.setup();

    await screen.findByRole("heading", { name: "原作解析から原稿出典採用まで" });
    await waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false));
    await selectProject(user);
    await user.click(screen.getByRole("button", { name: "Archive storesを初期化" }));

    await screen.findByText(/"initialized_stores"/);
    const write = fetchMock.mock.calls.find(([path, init]) => String(path).endsWith("/archive/initialize") && init?.method === "POST");
    expect(write?.[0]).toBe(`/api/v1/integrated-projects/${integratedId}/archive/initialize`);
    expect(write?.[1]?.body).toBeUndefined();
  });

  it("shows partial, unknown, and evidence refs from one bounded semantic result page", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/semantic-results")) return archiveResult([{ work_belonging: "unknown", article_coverage: "partial", decision: "hold", evidence_refs: [{ parse_run_id: "a".repeat(64), post_ordinal: 3 }] }]);
      return baseFetch(url.pathname, init) ?? response({ error: { code: "NOT_FOUND", message: "Not found" } }, 404);
    });
    renderPage(fetchMock as typeof fetch);
    const user = userEvent.setup();
    await selectProject(user);
    fireEvent.change(screen.getByLabelText("classification run ID"), { target: { value: "class-1" } });
    await user.click(screen.getByRole("button", { name: "results一覧" }));

    const output = await screen.findByText(/"work_belonging": "unknown"/);
    expect(output).toHaveTextContent('"article_coverage": "partial"');
    expect(output).toHaveTextContent('"decision": "hold"');
    expect(output).toHaveTextContent('"evidence_refs"');
    const request = fetchMock.mock.calls.find(([path]) => String(path).includes("/semantic-results?"));
    const url = new URL(String(request?.[0]), "http://test");
    expect(url.searchParams.get("classification_run_id")).toBe("class-1");
    expect(url.searchParams.get("offset")).toBe("0");
  });

  it("displays VERSION_CONFLICT and only refreshes after an explicit click", async () => {
    let postCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/curations/cur-1/decisions") && init?.method === "POST") {
        postCount += 1;
        return response({ error: { code: "VERSION_CONFLICT", message: "revision is stale", details: { current_revision: 9 } } }, 409);
      }
      if (url.pathname.endsWith("/curations/cur-1") && init?.method !== "POST") return archiveResult({ curation_id: "cur-1", current_revision: 9, manual_revision: 0, status: "partial" });
      return baseFetch(url.pathname, init) ?? response({ error: { code: "NOT_FOUND", message: "Not found" } }, 404);
    });
    renderPage(fetchMock as typeof fetch);
    const user = userEvent.setup();
    await selectProject(user);
    await user.type(screen.getByLabelText("curation ID"), "cur-1");
    await user.clear(screen.getByLabelText("curation expected revision（画面状態）"));
    await user.type(screen.getByLabelText("curation expected revision（画面状態）"), "8");
    fireEvent.change(screen.getByLabelText(/候補の明示採否/), { target: { value: JSON.stringify({ actor_label: "human", operations: [{ subject_key: "s1", decision: "hold", reason: "review", evidence_refs: [] }] }) } });
    await user.click(screen.getByRole("button", { name: "expected revision付きで採否を記録" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("VERSION_CONFLICT");
    expect(postCount).toBe(1);
    expect(screen.getByText(/自動再書込は行っていません/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "最新状態を再取得" }));

    await screen.findByText(/"current_revision"|"revision": 9/);
    expect(screen.getByLabelText("curation expected revision（画面状態）")).toHaveValue(9);
    expect(postCount).toBe(1);
    const write = fetchMock.mock.calls.find(([path, init]) => String(path).endsWith("/curations/cur-1/decisions") && init?.method === "POST");
    expect(JSON.parse(String(write?.[1]?.body))).toMatchObject({ expected_revision: 8, operations: [{ decision: "hold", subject_key: "s1" }] });
  }, 15000);

  it("keeps curation and manual match revisions independent through manual apply and snapshot", async () => {
    let manualRevision = 0;
    const manualBodies: Record<string, unknown>[] = [];
    const snapshotBodies: Record<string, unknown>[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/curations/cur-1/manual-match-decisions") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        manualBodies.push(body);
        manualRevision = 1;
        return archiveResult({ curation_id: "cur-1", revision: manualRevision, operation_count: 1, reused: false });
      }
      if (url.pathname.endsWith("/curations/cur-1/snapshots") && init?.method === "POST") {
        snapshotBodies.push(JSON.parse(String(init.body)) as Record<string, unknown>);
        return archiveResult({ snapshot_id: 7, curation_id: "cur-1", revision: 1 });
      }
      if (url.pathname.endsWith("/curations/cur-1") && init?.method !== "POST") {
        return archiveResult({ curation_id: "cur-1", current_revision: 1, manual_revision: manualRevision });
      }
      return baseFetch(url.pathname, init) ?? response({ error: { code: "NOT_FOUND", message: "Not found" } }, 404);
    });
    renderPage(fetchMock as typeof fetch);
    const user = userEvent.setup();
    await selectProject(user);
    await user.type(screen.getByLabelText("curation ID"), "cur-1");
    await user.click(screen.getByRole("button", { name: "curation detail・revision再取得" }));
    await screen.findByText(/"current_revision": 1/);
    await waitFor(() => {
      expect(screen.getByLabelText("curation expected revision（画面状態）")).toHaveValue(1);
      expect(screen.getByLabelText("manual match expected revision（画面状態）")).toHaveValue(0);
    });

    fireEvent.change(screen.getByLabelText(/manual match decisions/), {
      target: { value: JSON.stringify({ actor_label: "human", operations: [{ article_parse_run_id: "parse-1", article_post_ordinal: 1, candidate_ordinal: 0, subject_key: "s1", decision: "adopt", reason: "matched", evidence_refs: [] }] }) },
    });
    await user.click(screen.getByRole("button", { name: "manual match decisionsを適用" }));

    await waitFor(() => {
      expect(screen.getByLabelText("manual match expected revision（画面状態）")).toHaveValue(1);
    });
    expect(manualBodies).toHaveLength(1);
    expect(manualBodies[0]).toMatchObject({ expected_revision: 0 });
    expect(screen.getByLabelText("curation expected revision（画面状態）")).toHaveValue(1);

    await user.click(screen.getByRole("button", { name: "順序を確定してsnapshot作成" }));
    await waitFor(() => expect(snapshotBodies).toHaveLength(1));
    expect(snapshotBodies[0]).toMatchObject({ expected_revision: 1 });
    expect(screen.getByLabelText("curation expected revision（画面状態）")).toHaveValue(1);
    expect(screen.getByLabelText("manual match expected revision（画面状態）")).toHaveValue(1);
  }, 15000);

  it("refreshes only manual match revision after its VERSION_CONFLICT without retrying the POST", async () => {
    let curationReads = 0;
    let postCount = 0;
    const manualBodies: Record<string, unknown>[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/curations/cur-1/manual-match-decisions") && init?.method === "POST") {
        postCount += 1;
        manualBodies.push(JSON.parse(String(init.body)) as Record<string, unknown>);
        return response({ error: { code: "VERSION_CONFLICT", message: "manual revision is stale", details: { current_revision: 2 } } }, 409);
      }
      if (url.pathname.endsWith("/curations/cur-1") && init?.method !== "POST") {
        curationReads += 1;
        return archiveResult({ curation_id: "cur-1", current_revision: 1, manual_revision: curationReads === 1 ? 0 : 2 });
      }
      return baseFetch(url.pathname, init) ?? response({ error: { code: "NOT_FOUND", message: "Not found" } }, 404);
    });
    renderPage(fetchMock as typeof fetch);
    const user = userEvent.setup();
    await selectProject(user);
    await user.type(screen.getByLabelText("curation ID"), "cur-1");
    await user.click(screen.getByRole("button", { name: "curation detail・revision再取得" }));
    await waitFor(() => expect(screen.getByLabelText("manual match expected revision（画面状態）")).toHaveValue(0));
    fireEvent.change(screen.getByLabelText(/manual match decisions/), {
      target: { value: JSON.stringify({ actor_label: "human", operations: [{ article_parse_run_id: "parse-1", article_post_ordinal: 1, candidate_ordinal: 0, subject_key: "s1", decision: "hold", reason: "review", evidence_refs: [] }] }) },
    });
    await user.click(screen.getByRole("button", { name: "manual match decisionsを適用" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("VERSION_CONFLICT");
    expect(postCount).toBe(1);
    expect(manualBodies[0]).toMatchObject({ expected_revision: 0 });
    await user.click(screen.getByRole("button", { name: "最新状態を再取得" }));
    await waitFor(() => expect(screen.getByLabelText("manual match expected revision（画面状態）")).toHaveValue(2));

    expect(screen.getByLabelText("curation expected revision（画面状態）")).toHaveValue(1);
    expect(postCount).toBe(1);
    expect(curationReads).toBe(2);
  }, 15000);

  it("shows REST validation failures without retrying the source write", async () => {
    let postCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/sources/acquire-http") && init?.method === "POST") {
        postCount += 1;
        return response({ error: { code: "VALIDATION_ERROR", message: "The URL is not allowed", details: { field: "url" } } }, 400);
      }
      return baseFetch(url.pathname, init) ?? response({ error: { code: "NOT_FOUND", message: "Not found" } }, 404);
    });
    renderPage(fetchMock as typeof fetch);
    const user = userEvent.setup();
    await selectProject(user);
    await user.type(screen.getByLabelText("URL", { exact: true }), "https://example.test/source");
    await user.click(screen.getAllByRole("button", { name: "取得" })[0]!);

    expect(await screen.findByRole("alert")).toHaveTextContent("VALIDATION_ERROR");
    expect(screen.getByRole("alert")).toHaveTextContent("The URL is not allowed");
    expect(postCount).toBe(1);
  }, 15000);

  it("keeps snapshot-only draft content unchanged and sends HTML only after selection", async () => {
    let draft: DraftDocumentRead = { id: 44, work_id: 2, episode_id: 7, revision: 3, parent_draft_id: null, format: "document", content: { type: "novel_document", schema_version: 1, blocks: [{ id: "block-1", type: "narration", html: "<p>before</p>", attrs: {}, annotations: {} }] }, source_agent: null, change_summary: "fixture", created_at: "2026-12-29T00:00:00Z" };
    const adoptionBodies: unknown[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://test");
      if (url.pathname.endsWith("/source-snapshots/snap-1/adopt") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        adoptionBodies.push(body);
        if ("html" in body) draft = { ...draft, id: 45, revision: 4, parent_draft_id: 44, content: { ...draft.content, blocks: [{ ...draft.content.blocks[0], html: String(body.html) }] } };
        return archiveResult({ adopted: true });
      }
      if (url.pathname.endsWith("/episodes/7/draft")) return projectEnvelope(draft);
      return baseFetch(url.pathname, init) ?? response({ error: { code: "NOT_FOUND", message: "Not found" } }, 404);
    });
    renderPage(fetchMock as typeof fetch);
    const user = userEvent.setup();
    await selectProject(user);
    await user.type(screen.getByLabelText("source snapshot ID"), "snap-1");
    await user.selectOptions(screen.getByRole("combobox", { name: "同じNovel project内のtarget episode" }), "7");
    await waitFor(() => expect(screen.getByText(/draft ID/)).toHaveTextContent("44"));
    await user.type(screen.getByLabelText("採用理由"), "Use reviewed snapshot");
    await user.click(screen.getByRole("button", { name: "snapshotを明示採用" }));
    await screen.findByText(/draft ID・revision・本文は変わっていません/);
    expect(adoptionBodies[0]).not.toHaveProperty("html");
    expect(draft.revision).toBe(3);

    await user.click(screen.getByLabelText("HTML本文を明示的に変更する"));
    await user.type(screen.getByLabelText("採用するHTML本文"), "<p>after</p>");
    await user.click(screen.getByRole("button", { name: "snapshotを明示採用" }));
    await screen.findByText(/draft revisionが3から4へ更新/);
    expect(adoptionBodies[1]).toMatchObject({ html: "<p>after</p>", expected_draft_id: 44, expected_revision: 3 });
  }, 15000);
});
