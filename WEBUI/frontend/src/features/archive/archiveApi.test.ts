import { afterEach, describe, expect, it, vi } from "vitest";
import { archiveApi } from "./archiveApi";

function jsonResponse(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function constantFetch(value: unknown, status = 200) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    void input;
    void init;
    return jsonResponse(value, status);
  });
}

describe("integrated Archive REST client", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reads Registry projects without implicitly selecting one", async () => {
    const fetchMock = constantFetch({ projects: [] });
    vi.stubGlobal("fetch", fetchMock);

    await archiveApi.listIntegratedProjects();

    expect(fetchMock).toHaveBeenCalledWith("/api/v1/integrated-projects", expect.objectContaining({ body: undefined }));
  });

  it("scopes initialization and local acquisition to the explicit integrated UUID", async () => {
    const fetchMock = constantFetch({
      integrated_project_id: "integrated-1",
      workspace_id: "workspace-1",
      project_uuid: "archive-1",
      result: {},
    });
    vi.stubGlobal("fetch", fetchMock);

    await archiveApi.initialize("integrated-1");
    await archiveApi.acquireLocal("integrated-1", {
      source_root_index: 2,
      relative_path: "fixtures/story.txt",
    });

    expect(fetchMock.mock.calls.map(([path, init]) => [String(path), init?.method, init?.body])).toEqual([
      ["/api/v1/integrated-projects/integrated-1/archive/initialize", "POST", undefined],
      ["/api/v1/integrated-projects/integrated-1/archive/sources/acquire-local", "POST", JSON.stringify({ source_root_index: 2, relative_path: "fixtures/story.txt" })],
    ]);
  });

  it("sends bounded body and NovelExport cursor values as one page request", async () => {
    const fetchMock = constantFetch({
      integrated_project_id: "integrated-1",
      workspace_id: "workspace-1",
      project_uuid: "archive-1",
      result: { next_cursor: { item_offset: 0, body_offset: 1000 } },
    });
    vi.stubGlobal("fetch", fetchMock);

    await archiveApi.getParseRun("integrated-1", "run/one", { limit: 100, offset: 25, body_offset: 1000, body_chars: 1000 });
    await archiveApi.getEpisodeExportPage("integrated-1", "restore 1", 9, { revision: 2, item_offset: 0, body_offset: 1000, item_limit: 25, byte_budget: 24000 });

    const first = new URL(String(fetchMock.mock.calls[0]?.[0]), "http://test");
    const second = new URL(String(fetchMock.mock.calls[1]?.[0]), "http://test");
    expect(first.pathname).toBe("/api/v1/integrated-projects/integrated-1/archive/parse-runs/run%2Fone");
    expect(first.searchParams.get("offset")).toBe("25");
    expect(first.searchParams.get("body_offset")).toBe("1000");
    expect(first.searchParams.get("body_chars")).toBe("1000");
    expect(second.pathname).toBe("/api/v1/integrated-projects/integrated-1/archive/episode-restores/restore%201/episodes/9/page");
    expect(second.searchParams.get("revision")).toBe("2");
    expect(second.searchParams.get("item_offset")).toBe("0");
    expect(second.searchParams.get("body_offset")).toBe("1000");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("passes REST validation and CAS errors through with their domain codes", async () => {
    const fetchMock = constantFetch({
      error: {
        code: "VERSION_CONFLICT",
        message: "revision is stale",
        project_id: "integrated-1",
        details: { current_revision: 4 },
      },
    }, 409);
    vi.stubGlobal("fetch", fetchMock);

    await expect(archiveApi.applyCurationDecisions("integrated-1", "cur-1", {
      expected_revision: 3,
      actor_label: "human",
      operations: [],
    })).rejects.toMatchObject({ code: "VERSION_CONFLICT", status: 409 });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/integrated-projects/integrated-1/archive/curations/cur-1/decisions",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ expected_revision: 3, actor_label: "human", operations: [] }) }),
    );
  });

  it("rejects an Archive response that escapes the selected integrated project", async () => {
    const fetchMock = constantFetch({
      integrated_project_id: "other-project",
      workspace_id: "workspace-1",
      project_uuid: "archive-1",
      result: [],
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(archiveApi.listSources("integrated-1")).rejects.toMatchObject({
      code: "PROTOCOL_ERROR",
      projectId: "integrated-1",
    });
  });
});
