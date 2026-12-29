import { expect, test } from "@playwright/test";

const integratedId = "11111111-1111-4111-8111-111111111111";
const project = {
  integrated_project_id: integratedId,
  novel_slug: "archive-fixture",
  archive_workspace_id: "22222222-2222-4222-8222-222222222222",
  archive_project_uuid: "33333333-3333-4333-8333-333333333333",
  created_at: "2026-12-29T00:00:00Z",
  updated_at: "2026-12-29T00:00:00Z",
};

function archiveResult(result: unknown) {
  return { integrated_project_id: integratedId, workspace_id: project.archive_workspace_id, project_uuid: project.archive_project_uuid, result };
}

test("runs the explicit Archive workflow through bounded preview and snapshot-only adoption", async ({ page }) => {
  const requests: Array<{ path: string; method: string; body: unknown; search: URLSearchParams }> = [];
  const draft = {
    id: 44,
    work_id: 2,
    episode_id: 5,
    revision: 3,
    parent_draft_id: null,
    format: "document",
    content: { type: "novel_document", schema_version: 1, blocks: [{ id: "fixture-block", type: "narration", html: "<p>Existing draft</p>", attrs: {}, annotations: {} }] },
    source_agent: null,
    change_summary: "fixture draft",
    created_at: "2026-12-29T00:00:00Z",
  };

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const method = request.method();
    const path = url.pathname;
    const body = method === "GET" ? undefined : request.postDataJSON() as unknown;
    requests.push({ path, method, body, search: url.searchParams });
    let payload: unknown;
    if (path === "/api/v1/integrated-projects" && method === "GET") payload = { projects: [project] };
    else if (path === `/api/v1/integrated-projects/${integratedId}` && method === "GET") payload = project;
    else if (path === "/api/v1/projects/archive-fixture/work" && method === "GET") payload = { project_id: "archive-fixture", data: { slug: "archive-fixture", working_title: "Archive Fixture" } };
    else if (path === "/api/v1/projects/archive-fixture/views/outline" && method === "GET") payload = { project_id: "archive-fixture", data: { chapters: [{ chapter: { id: 1, title: "Chapter" }, episodes: [{ episode: { id: 5, title: "Episode Five" }, scenes: [] }] }] } };
    else if (path.endsWith("/episodes/5/draft") && method === "GET") payload = { project_id: "archive-fixture", data: draft };
    else if (path.endsWith("/archive/sources") && method === "GET") payload = archiveResult([1, [{ source_id: "source-1", status: "captured" }]]);
    else if (path.endsWith("/archive/captures") && method === "GET") payload = archiveResult([1, [{ capture_id: 9, source_id: "source-1" }]]);
    else if (path.endsWith("/archive/initialize") && method === "POST") payload = archiveResult({ initialized_stores: ["source-store.sqlite3"] });
    else if (path.endsWith("/archive/sources/acquire-http") && method === "POST") payload = archiveResult({ source_id: "source-1", capture_id: 9, status: "captured" });
    else if (path.endsWith("/archive/captures/9/parse") && method === "POST") payload = archiveResult({ parse_run_id: "parse-1", status: "parsed" });
    else if (path.endsWith("/archive/author-identities") && method === "POST") payload = archiveResult({ author_identity_id: "identity-1" });
    else if (path.endsWith("/archive/matching-runs") && method === "POST") payload = archiveResult({ matching_run_id: "matching-1" });
    else if (path.endsWith("/archive/classification-runs") && method === "POST") payload = archiveResult({ classification_run_id: "classification-1", article_coverage: "partial", status: "partial" });
    else if (path.endsWith("/archive/semantic-tasks") && method === "POST") payload = archiveResult({ task_id: 77, subject_keys: ["subject-1"] });
    else if (path.endsWith("/archive/semantic-results") && method === "POST") payload = archiveResult([{ result_id: 88, work_belonging: "unknown", post_kind: "unknown", decision: "hold", evidence_refs: [{ parse_run_id: "parse-1", post_ordinal: 1 }] }]);
    else if (path.endsWith("/archive/curations") && method === "POST") payload = archiveResult({ curation_id: "curation-1", revision: 0 });
    else if (path.endsWith("/archive/curations/curation-1/decisions") && method === "POST") payload = archiveResult({ revision: 1, decision: "adopt" });
    else if (path.endsWith("/archive/curations/curation-1/snapshots") && method === "POST") payload = archiveResult({ snapshot_id: 12, revision: 1 });
    else if (path.endsWith("/archive/episode-restores") && method === "POST") payload = archiveResult({ restore_id: "restore-1", revision: 1, completeness: "partial" });
    else if (path.endsWith("/archive/episode-restores/restore-1/episodes/5/page") && method === "GET") {
      payload = archiveResult({ item_offset: Number(url.searchParams.get("item_offset")), body_offset: Number(url.searchParams.get("body_offset")), items: [{ subject_key: "subject-1", body_chunk: { offset: Number(url.searchParams.get("body_offset")), text: "body slice", complete: false } }], next_cursor: url.searchParams.get("body_offset") === "0" ? { item_offset: 0, body_offset: 10 } : null });
    } else if (path.endsWith("/archive/source-snapshots") && method === "POST") payload = archiveResult({ snapshot_id: "source-snapshot-1", completeness: "partial" });
    else if (path.endsWith("/archive/source-snapshots/source-snapshot-1/adopt") && method === "POST") payload = archiveResult({ adopted: true, draft_id: 44, revision: 3 });
    else if (path.endsWith("/archive/curations/curation-1") && method === "GET") payload = archiveResult({ curation_id: "curation-1", revision: 1 });
    else payload = { error: { code: "NOT_FOUND", message: `Fixture has no route for ${method} ${path}` } };
    const status = (payload as { error?: unknown }).error ? 404 : method === "POST" ? 201 : 200;
    await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(payload) });
    void body;
  });

  await page.goto("/projects/archive-fixture/archive");
  await page.getByLabel("Registry統合projectを選択").selectOption(integratedId);
  await expect(page.getByText(/すべてのArchive操作は選択中のproject UUID/)).toBeVisible();
  await page.getByRole("button", { name: "Archive storesを初期化" }).click();
  await expect(page.getByText(/initialized_stores/)).toBeVisible();

  await page.getByRole("button", { name: "source一覧を取得（最大100件）" }).click();
  await expect(page.getByText(/"source_id": "source-1"/)).toBeVisible();
  await page.getByLabel("URL", { exact: true }).fill("https://example.test/thread/1");
  await page.getByRole("button", { name: "取得", exact: true }).first().click();
  await expect(page.getByLabel("parseするcapture ID")).toHaveValue("9");
  await page.getByRole("button", { name: "capture一覧を取得（最大100件）" }).click();
  await expect(page.getByText(/"capture_id": 9/)).toBeVisible();
  await page.getByRole("button", { name: "captureをparse" }).click();
  await expect(page.getByLabel("parse run ID", { exact: true })).toHaveValue("parse-1");

  await page.getByLabel("author identity request").fill(JSON.stringify({ label: "Author", configured_by: "user", evidence: "fixture", trip_aliases: [], cap_aliases: [] }));
  await page.getByRole("button", { name: "identityを作成" }).click();
  await expect(page.getByLabel("author identity ID")).toHaveValue("identity-1");
  await page.getByLabel("matching run request").fill(JSON.stringify({ thread_parse_run_ids: ["parse-1"], article_parse_run_ids: ["parse-1"] }));
  await page.getByRole("button", { name: "matchingを実行" }).click();
  await expect(page.getByLabel("matching run ID")).toHaveValue("matching-1");
  await page.getByRole("button", { name: "classificationを実行" }).click();
  await expect(page.getByLabel("classification run ID")).toHaveValue("classification-1");

  await page.getByLabel("taskに含めるsubject key（1行に1つ、最大20件）").fill("subject-1");
  await page.getByRole("button", { name: "taskを作成" }).click();
  await expect(page.getByLabel("semantic task ID")).toHaveValue("77");
  await page.getByLabel("外部判定結果（evidence_refsを含むREST request JSON）").fill(JSON.stringify({ classification_run_id: "classification-1", results: [{ task_id: 77, task_fingerprint: "a".repeat(64), work_belonging: "unknown", work_reason: "uncertain", post_kind: "unknown", kind_reason: "uncertain", evidence_refs: [{ parse_run_id: "a".repeat(64), post_ordinal: 1 }], actor_label: "human", agent_profile: "external-agent-v1", confidence: "low", hold_reason: "review" }] }));
  await page.getByRole("button", { name: "semantic resultsを提出" }).click();

  await page.getByLabel("curation作成 request（選択したtask/result/revision）").fill(JSON.stringify({ classification_run_id: "classification-1", semantic_results: [{ task_id: 77, result_id: 88, revision: 1 }] }));
  await page.getByRole("button", { name: "curationを作成" }).click();
  await expect(page.getByLabel("curation ID")).toHaveValue("curation-1");
  await page.getByLabel(/候補の明示採否/).fill(JSON.stringify({ actor_label: "human", operations: [{ subject_key: "subject-1", decision: "adopt", reason: "reviewed", evidence_refs: [] }] }));
  await page.getByRole("button", { name: "expected revision付きで採否を記録" }).click();
  await page.getByLabel("確定順のsubject key（1行に1つ）").fill("subject-1");
  await page.getByRole("button", { name: "順序を確定してsnapshot作成" }).click();
  await expect(page.getByLabel("curation snapshot ID")).toHaveValue("12");

  await page.getByLabel("restoreのepisodes/items選択（明示入力）").fill(JSON.stringify({ episodes: [{ episode_key: "episode-1", episode_order: 1, order_state: "confirmed", title: "Episode One", title_state: "specified", subject_keys: ["subject-1"], article_refs: [] }], items: [{ subject_key: "subject-1", parse_run_id: "parse-1", post_ordinal: 1, role: "main", section: "main", body_inclusion: "included", reason: "explicit" }] }));
  await page.getByRole("button", { name: "指定したsnapshotからrestoreを作成" }).click();
  await expect(page.getByLabel("restore ID", { exact: true })).toHaveValue("restore-1");
  await page.getByLabel("preview episode ID").fill("5");
  await page.getByRole("button", { name: "preview pageを取得" }).click();
  await page.getByRole("button", { name: "次のbounded pageを取得" }).click();
  const previewCalls = requests.filter((request) => request.path.endsWith("/episode-restores/restore-1/episodes/5/page"));
  expect(previewCalls).toHaveLength(2);
  expect(previewCalls[1]?.search.get("item_offset")).toBe("0");
  expect(previewCalls[1]?.search.get("body_offset")).toBe("10");
  await expect(page.locator("pre.archive-json-view").last()).toContainText("\"next_cursor\": null");

  await page.getByRole("button", { name: "source snapshotをcapture" }).click();
  await expect(page.getByLabel("source snapshot ID")).toHaveValue("source-snapshot-1");
  await page.getByLabel("同じNovel project内のtarget episode").selectOption("5");
  await expect(page.getByText(/現在のdraft ID/)).toContainText("44");
  await page.getByLabel("採用理由").fill("Reviewed fixture snapshot");
  await page.getByRole("button", { name: "snapshotを明示採用" }).click();
  await expect(page.getByText(/draft ID・revision・本文は変わっていません/)).toBeVisible();

  const writes = requests.filter((request) => request.method !== "GET");
  expect(writes.some((write) => write.path.endsWith("/archive/initialize"))).toBe(true);
  expect(writes.find((write) => write.path.endsWith("/archive/curations/curation-1/decisions"))?.body).toMatchObject({ expected_revision: 0 });
  expect(writes.find((write) => write.path.endsWith("/archive/source-snapshots/source-snapshot-1/adopt"))?.body).not.toHaveProperty("html");
  expect(writes.some((write) => write.path.endsWith("/episodes/5/drafts"))).toBe(false);
});
