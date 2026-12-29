import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { ApiError, isApiError } from "../../api/errors";
import type { DraftDocumentRead, OutlineView } from "../../api/types";
import { AppShell } from "../../components/layout/AppShell";
import { Button } from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import { FieldLabel, TextInput } from "../../components/ui/Field";
import { fetchOutline } from "../structure/structureApi";
import { fetchFreshLatestDocument } from "../manuscript/manuscriptApi";
import { fetchWork } from "../projects/projectApi";
import {
  archiveApi,
  type ArchiveRecord,
} from "./archiveApi";

type Output = { label: string; value: unknown };
type RefreshAction = () => Promise<unknown>;

const emptyIdentity = JSON.stringify(
  { label: "", configured_by: "user", evidence: "", trip_aliases: [], cap_aliases: [] },
  null,
  2,
);
const emptyMatching = JSON.stringify({ thread_parse_run_ids: [], article_parse_run_ids: [] }, null, 2);
const emptySemanticResults = JSON.stringify({ classification_run_id: "", results: [] }, null, 2);
const emptyCurationSelection = JSON.stringify({ classification_run_id: "", semantic_results: [] }, null, 2);
const emptyDecisionBody = JSON.stringify({ actor_label: "human", operations: [] }, null, 2);
const emptyManualMatchBody = JSON.stringify({ actor_label: "human", operations: [] }, null, 2);
const emptyRestoreSelection = JSON.stringify({ episodes: [], items: [] }, null, 2);

export function ArchivePage() {
  const { projectId = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const integratedProjectId = searchParams.get("integrated_project_id") ?? "";
  const [busy, setBusy] = useState("");
  const [output, setOutput] = useState<Output | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [localError, setLocalError] = useState("");
  const [conflictRefresh, setConflictRefresh] = useState<RefreshAction | null>(null);
  const [conflictRefreshBusy, setConflictRefreshBusy] = useState(false);

  const projectsQuery = useQuery({
    queryKey: ["integrated-archive", "registry"],
    queryFn: () => archiveApi.listIntegratedProjects(),
    retry: false,
  });
  const projectQuery = useQuery({
    queryKey: ["integrated-archive", "project", integratedProjectId],
    queryFn: () => archiveApi.getIntegratedProject(integratedProjectId),
    enabled: integratedProjectId.length > 0,
    retry: false,
  });
  const workQuery = useQuery({
    queryKey: ["project-work", projectId],
    queryFn: () => fetchWork(projectId),
    enabled: projectId.length > 0,
    retry: false,
  });
  const outlineQuery = useQuery<OutlineView>({
    queryKey: ["project-outline", projectId],
    queryFn: () => fetchOutline(projectId),
    enabled: projectId.length > 0,
    retry: false,
  });

  const integratedProject = projectQuery.data;
  const registryProjects = projectsQuery.data?.projects ?? [];
  const slugMatches = Boolean(
    integratedProject?.novel_slug &&
      workQuery.data?.slug &&
      integratedProject.novel_slug === workQuery.data.slug,
  );
  const workflowReady = Boolean(integratedProjectId && integratedProject);
  const novelTargetReady = workflowReady && slugMatches;

  const [httpUrl, setHttpUrl] = useState("");
  const [sourceRootIndex, setSourceRootIndex] = useState("0");
  const [relativePath, setRelativePath] = useState("");
  const [seedUrls, setSeedUrls] = useState("");
  const [maxTargets, setMaxTargets] = useState("100");
  const [sourceOffset, setSourceOffset] = useState("0");
  const [captureOffset, setCaptureOffset] = useState("0");
  const [parseRunOffset, setParseRunOffset] = useState("0");
  const [captureId, setCaptureId] = useState("");
  const [parseRunId, setParseRunId] = useState("");
  const [parseOffset, setParseOffset] = useState("0");
  const [parseBodyOffset, setParseBodyOffset] = useState("0");
  const [parseBodyChars, setParseBodyChars] = useState("1000");
  const [identityOffset, setIdentityOffset] = useState("0");
  const [matchingOffset, setMatchingOffset] = useState("0");
  const [classificationOffset, setClassificationOffset] = useState("0");

  const [identityBody, setIdentityBody] = useState(emptyIdentity);
  const [identityId, setIdentityId] = useState("");
  const [matchingBody, setMatchingBody] = useState(emptyMatching);
  const [matchingRunId, setMatchingRunId] = useState("");
  const [classificationRunId, setClassificationRunId] = useState("");
  const [articleCoverage, setArticleCoverage] = useState("unknown");
  const [subjectKeys, setSubjectKeys] = useState("");
  const [semanticTaskOffset, setSemanticTaskOffset] = useState("0");
  const [semanticResultOffset, setSemanticResultOffset] = useState("0");
  const [semanticTaskId, setSemanticTaskId] = useState("");
  const [semanticBodyOffset, setSemanticBodyOffset] = useState("0");
  const [semanticResultsBody, setSemanticResultsBody] = useState(emptySemanticResults);

  const [curationSelectionBody, setCurationSelectionBody] = useState(emptyCurationSelection);
  const [curationId, setCurationId] = useState("");
  const [curationRevision, setCurationRevision] = useState("0");
  const [candidateOffset, setCandidateOffset] = useState("0");
  const [curationListOffset, setCurationListOffset] = useState("0");
  const [candidateHistoryOffset, setCandidateHistoryOffset] = useState("0");
  const [manualHistoryOffset, setManualHistoryOffset] = useState("0");
  const [historySubjectKey, setHistorySubjectKey] = useState("");
  const [manualParseRunId, setManualParseRunId] = useState("");
  const [manualPostOrdinal, setManualPostOrdinal] = useState("1");
  const [manualRevision, setManualRevision] = useState("0");
  const [decisionBody, setDecisionBody] = useState(emptyDecisionBody);
  const [manualMatchBody, setManualMatchBody] = useState(emptyManualMatchBody);
  const [orderedSubjectKeys, setOrderedSubjectKeys] = useState("");
  const [snapshotId, setSnapshotId] = useState("");
  const [curationSnapshotOffset, setCurationSnapshotOffset] = useState("0");

  const [restoreBody, setRestoreBody] = useState(emptyRestoreSelection);
  const [restoreId, setRestoreId] = useState("");
  const [restoreRevision, setRestoreRevision] = useState("1");
  const [restoreEpisodeId, setRestoreEpisodeId] = useState("");
  const [exportItemOffset, setExportItemOffset] = useState("0");
  const [exportBodyOffset, setExportBodyOffset] = useState("0");
  const [exportItemLimit, setExportItemLimit] = useState("50");
  const [exportByteBudget, setExportByteBudget] = useState("48000");

  const [sourceSnapshotId, setSourceSnapshotId] = useState("");
  const [snapshotPageOffset, setSnapshotPageOffset] = useState("0");
  const [adoptionOffset, setAdoptionOffset] = useState("0");
  const [contentItemOffset, setContentItemOffset] = useState("0");
  const [contentBodyOffset, setContentBodyOffset] = useState("0");
  const [targetEpisodeId, setTargetEpisodeId] = useState("");
  const [adoptionReason, setAdoptionReason] = useState("");
  const [includeHtml, setIncludeHtml] = useState(false);
  const [adoptionHtml, setAdoptionHtml] = useState("");
  const [includeMetadata, setIncludeMetadata] = useState(false);
  const [metadataJson, setMetadataJson] = useState("{}");
  const [sourceAgent, setSourceAgent] = useState("");
  const [adoptionVerification, setAdoptionVerification] = useState("");

  async function execute<T>(
    label: string,
    action: () => Promise<T>,
    onSuccess?: (result: T) => void,
    refresh?: RefreshAction,
  ): Promise<T | undefined> {
    setBusy(label);
    setError(null);
    setLocalError("");
    setNotice("");
    setConflictRefresh(null);
    try {
      const result = await action();
      setOutput({ label, value: result });
      onSuccess?.(result);
      return result;
    } catch (caught) {
      if (isApiError(caught)) {
        setError(caught);
        if (caught.code === "VERSION_CONFLICT" && refresh) setConflictRefresh(() => refresh);
      } else {
        setLocalError(caught instanceof Error ? caught.message : "操作に失敗しました。");
      }
      return undefined;
    } finally {
      setBusy("");
    }
  }

  async function refreshConflict() {
    if (!conflictRefresh || conflictRefreshBusy) return;
    setConflictRefreshBusy(true);
    try {
      const result = await conflictRefresh();
      setOutput({ label: "最新状態を再取得", value: result });
      setError(null);
      setNotice("最新状態を再取得しました。変更内容を確認してから再操作してください。");
    } catch (caught) {
      if (isApiError(caught)) setError(caught);
      else setLocalError(caught instanceof Error ? caught.message : "再取得に失敗しました。");
    } finally {
      setConflictRefreshBusy(false);
    }
  }

  function selectIntegratedProject(value: string) {
    if (value !== integratedProjectId) {
      setHttpUrl("");
      setSourceRootIndex("0");
      setRelativePath("");
      setSeedUrls("");
      setMaxTargets("100");
      setSourceOffset("0");
      setCaptureOffset("0");
      setParseRunOffset("0");
      setCaptureId("");
      setParseRunId("");
      setParseOffset("0");
      setParseBodyOffset("0");
      setParseBodyChars("1000");
      setIdentityOffset("0");
      setMatchingOffset("0");
      setClassificationOffset("0");
      setIdentityBody(emptyIdentity);
      setIdentityId("");
      setMatchingBody(emptyMatching);
      setMatchingRunId("");
      setClassificationRunId("");
      setArticleCoverage("unknown");
      setSubjectKeys("");
      setSemanticTaskOffset("0");
      setSemanticResultOffset("0");
      setSemanticTaskId("");
      setSemanticBodyOffset("0");
      setSemanticResultsBody(emptySemanticResults);
      setCurationSelectionBody(emptyCurationSelection);
      setCurationId("");
      setCurationRevision("0");
      setCandidateOffset("0");
      setCurationListOffset("0");
      setCandidateHistoryOffset("0");
      setManualHistoryOffset("0");
      setHistorySubjectKey("");
      setManualParseRunId("");
      setManualPostOrdinal("1");
      setManualRevision("0");
      setDecisionBody(emptyDecisionBody);
      setManualMatchBody(emptyManualMatchBody);
      setOrderedSubjectKeys("");
      setSnapshotId("");
      setCurationSnapshotOffset("0");
      setRestoreBody(emptyRestoreSelection);
      setRestoreId("");
      setRestoreRevision("1");
      setRestoreEpisodeId("");
      setExportItemOffset("0");
      setExportBodyOffset("0");
      setExportItemLimit("50");
      setExportByteBudget("48000");
      setSourceSnapshotId("");
      setSnapshotPageOffset("0");
      setAdoptionOffset("0");
      setContentItemOffset("0");
      setContentBodyOffset("0");
      setTargetEpisodeId("");
      setAdoptionReason("");
      setIncludeHtml(false);
      setAdoptionHtml("");
      setIncludeMetadata(false);
      setMetadataJson("{}");
      setSourceAgent("");
      setAdoptionVerification("");
    }
    setSearchParams(value ? { integrated_project_id: value } : {});
    setOutput(null);
    setError(null);
    setLocalError("");
    setConflictRefresh(null);
    setNotice("");
  }

  function parseObject(text: string): ArchiveRecord {
    const value: unknown = JSON.parse(text);
    if (!isRecord(value)) throw new Error("JSONオブジェクトを入力してください。");
    return value;
  }

  function setIdentifier(value: unknown, keys: string[], setter: (id: string) => void) {
    const identifier = findIdentifier(value, keys);
    if (identifier !== null) setter(identifier);
  }

  function syncCurationRevisions(value: unknown) {
    setIdentifier(value, ["current_revision"], setCurationRevision);
    setIdentifier(value, ["manual_revision"], setManualRevision);
  }

  async function refreshCuration() {
    const result = await archiveApi.getCuration(integratedProjectId, curationId);
    syncCurationRevisions(result);
    return result;
  }

  function executeJson(
    label: string,
    text: string,
    action: (body: ArchiveRecord) => Promise<unknown>,
    onSuccess?: (result: unknown) => void,
    refresh?: RefreshAction,
  ) {
    try {
      const body = parseObject(text);
      void execute(label, async () => {
        return action(body);
      }, onSuccess, refresh);
    } catch (caught) {
      setLocalError(caught instanceof Error ? caught.message : "JSONを確認してください。");
    }
  }

  const episodes = flattenEpisodes(outlineQuery.data);
  const selectedEpisode = episodes.find((episode) => String(episode.id) === targetEpisodeId) ?? null;
  const draftQuery = useQuery<DraftDocumentRead | null>({
    queryKey: ["archive-target-draft", projectId, targetEpisodeId],
    queryFn: () => fetchFreshLatestDocument(projectId, Number(targetEpisodeId)),
    enabled: novelTargetReady && targetEpisodeId.length > 0,
    retry: false,
  });

  if (!projectId) return <main className="empty-state"><h1>Archive route is missing a Novel project.</h1></main>;

  return (
    <AppShell projectId={projectId}>
      <div className="archive-page">
        <header className="page-heading">
          <div>
            <p className="eyebrow">Integrated Archive</p>
            <h1>原作解析から原稿出典採用まで</h1>
            <p className="helper-text">REST APIを通して段階ごとに確認します。外部判定は利用者が作成・提出します。</p>
          </div>
        </header>

        <Card>
          <div className="archive-project-select">
            <div className="field-group">
              <FieldLabel htmlFor="integrated-project">Registry統合projectを選択</FieldLabel>
              <select
                id="integrated-project"
                className="field-control"
                value={integratedProjectId}
                disabled={busy.length > 0}
                onChange={(event) => selectIntegratedProject(event.target.value)}
              >
                <option value="">選択してください</option>
                {registryProjects.map((project) => (
                  <option key={project.integrated_project_id} value={project.integrated_project_id}>
                    {project.novel_slug ?? "Novel未設定"} · {project.integrated_project_id}
                  </option>
                ))}
              </select>
            </div>
            <Button type="button" variant="secondary" onClick={() => void projectsQuery.refetch()} disabled={projectsQuery.isFetching}>
              Registry再取得
            </Button>
          </div>
          {projectsQuery.isPending && <p role="status">Registryを読み込み中…</p>}
          {projectsQuery.isError && <p role="alert">Registryを読み込めませんでした。</p>}
          {integratedProjectId && projectQuery.isPending && <p role="status">選択中projectを確認中…</p>}
          {integratedProjectId && projectQuery.isError && <p role="alert">選択したRegistry projectを取得できませんでした。</p>}
          {integratedProject && (
            <dl className="record-summary archive-project-summary">
              <SummaryField label="Integrated project UUID" value={integratedProject.integrated_project_id} />
              <SummaryField label="Novel slug" value={integratedProject.novel_slug ?? "未設定"} />
              <SummaryField label="Archive workspace UUID" value={integratedProject.archive_workspace_id ?? "未設定"} />
              <SummaryField label="Archive project UUID" value={integratedProject.archive_project_uuid ?? "未設定"} />
              <SummaryField label="現在のNovel project slug" value={workQuery.data?.slug ?? (workQuery.isPending ? "読み込み中…" : "取得できません") } />
            </dl>
          )}
          {integratedProject && !slugMatches && (
            <p role="status">選択したRegistry projectのNovel slugは現在のNovel routeと一致しません。Archive処理は利用でき、Novel-owned target draftの選択・採用には一致するNovel routeを開いてください。</p>
          )}
          {workflowReady && (
            <p className="archive-scope-note">すべてのArchive操作は選択中のproject UUID <code>{integratedProjectId}</code> に限定されます。</p>
          )}
        </Card>

        {!integratedProjectId && <p className="archive-guidance">作業を始めるには、Registryから統合projectを明示的に選択してください。</p>}

        <section className="archive-step" aria-labelledby="archive-step-sources">
          <StepHeading number="1" id="archive-step-sources" title="原作取得・parse" />
          <Card>
            <p className="helper-text">初期化は明示操作です。GETでは初期化しません。local取得はサーバー許可rootの番号と相対pathだけを送信します。</p>
            <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("Archive初期化", () => archiveApi.initialize(integratedProjectId))}>
              Archive storesを初期化
            </Button>
            <div className="archive-form-grid">
              <form className="archive-form" onSubmit={(event) => { event.preventDefault(); void execute("HTTP source取得", () => archiveApi.acquireHttp(integratedProjectId, { url: httpUrl }), (result) => setIdentifier(result, ["capture_id", "id"], (value) => setCaptureId(value))); }}>
                <h3>HTTP source取得</h3>
                <div className="field-group"><FieldLabel htmlFor="archive-http-url">URL</FieldLabel><TextInput id="archive-http-url" type="url" required value={httpUrl} onChange={(event) => setHttpUrl(event.target.value)} /></div>
                <Button type="submit" disabled={!workflowReady || busy.length > 0}>取得</Button>
              </form>
              <form className="archive-form" onSubmit={(event) => { event.preventDefault(); void execute("許可root内local source取得", () => archiveApi.acquireLocal(integratedProjectId, { source_root_index: Number(sourceRootIndex), relative_path: relativePath }), (result) => setIdentifier(result, ["capture_id", "id"], (value) => setCaptureId(value))); }}>
                <h3>許可root内のlocal file取得</h3>
                <div className="archive-inline-fields">
                  <div className="field-group"><FieldLabel htmlFor="archive-root-index">許可root番号</FieldLabel><TextInput id="archive-root-index" type="number" min="0" max="31" required value={sourceRootIndex} onChange={(event) => setSourceRootIndex(event.target.value)} /></div>
                  <div className="field-group"><FieldLabel htmlFor="archive-relative-path">rootからの相対path</FieldLabel><TextInput id="archive-relative-path" required value={relativePath} onChange={(event) => setRelativePath(event.target.value)} /></div>
                </div>
                <Button type="submit" disabled={!workflowReady || busy.length > 0}>取得</Button>
              </form>
              <form className="archive-form" onSubmit={(event) => { event.preventDefault(); const urls = seedUrls.split(/\r?\n/).map((url) => url.trim()).filter(Boolean); void execute("対応siteのsource探索", () => archiveApi.discoverSources(integratedProjectId, { seed_urls: urls, max_targets: Number(maxTargets) })); }}>
                <h3>対応siteのsource探索</h3>
                <div className="field-group"><FieldLabel htmlFor="archive-seed-urls">seed URL（1行に1つ）</FieldLabel><textarea id="archive-seed-urls" className="field-control" rows={3} value={seedUrls} onChange={(event) => setSeedUrls(event.target.value)} /></div>
                <div className="field-group"><FieldLabel htmlFor="archive-max-targets">最大target数</FieldLabel><TextInput id="archive-max-targets" type="number" min="0" max="500" value={maxTargets} onChange={(event) => setMaxTargets(event.target.value)} /></div>
                <Button type="submit" disabled={!workflowReady || busy.length > 0}>探索・取得</Button>
              </form>
            </div>
            <div className="archive-form-grid">
              <OffsetField label="source一覧 offset" value={sourceOffset} onChange={setSourceOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("source一覧", () => archiveApi.listSources(integratedProjectId, 100, numeric(sourceOffset)))}>source一覧を取得（最大100件）</Button>
              <OffsetField label="capture一覧 offset" value={captureOffset} onChange={setCaptureOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("capture一覧", () => archiveApi.listCaptures(integratedProjectId, { limit: 100, offset: numeric(captureOffset) }))}>capture一覧を取得（最大100件）</Button>
              <div className="field-group"><FieldLabel htmlFor="archive-capture-id">parseするcapture ID</FieldLabel><TextInput id="archive-capture-id" inputMode="numeric" value={captureId} onChange={(event) => setCaptureId(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !positiveNumber(captureId) || busy.length > 0} onClick={() => void execute("captureをparse", () => archiveApi.parseCapture(integratedProjectId, Number(captureId), {}), (result) => setIdentifier(result, ["parse_run_id", "run_id", "id"], setParseRunId))}>captureをparse</Button>
              <OffsetField label="parse run一覧 offset" value={parseRunOffset} onChange={setParseRunOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("parse run一覧", () => archiveApi.listParseRuns(integratedProjectId, 100, numeric(parseRunOffset)))}>parse run一覧を取得</Button>
            </div>
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-parse-run-id">parse run ID</FieldLabel><TextInput id="archive-parse-run-id" value={parseRunId} onChange={(event) => setParseRunId(event.target.value)} /></div>
              <OffsetField label="post offset" value={parseOffset} onChange={setParseOffset} />
              <OffsetField label="本文offset（code point）" value={parseBodyOffset} onChange={setParseBodyOffset} />
              <div className="field-group"><FieldLabel htmlFor="archive-parse-body-chars">本文文字数（最大1000）</FieldLabel><TextInput id="archive-parse-body-chars" type="number" min="1" max="1000" value={parseBodyChars} onChange={(event) => setParseBodyChars(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !parseRunId || busy.length > 0} onClick={() => void execute("parse run bounded page", () => archiveApi.getParseRun(integratedProjectId, parseRunId, { limit: 100, offset: numeric(parseOffset), body_offset: numeric(parseBodyOffset), body_chars: numeric(parseBodyChars) }))}>parse pageを取得</Button>
            </div>
          </Card>
        </section>

        <section className="archive-step" aria-labelledby="archive-step-classification">
          <StepHeading number="2" id="archive-step-classification" title="author identity・matching・classification" />
          <Card>
            <JsonRequest label="author identity request" value={identityBody} onChange={setIdentityBody} buttonLabel="identityを作成" disabled={!workflowReady || busy.length > 0} onSubmit={() => executeJson("author identity作成", identityBody, (body) => archiveApi.createAuthorIdentity(integratedProjectId, body), (result) => setIdentifier(result, ["author_identity_id", "identity_id", "id"], setIdentityId))} />
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-identity-id">author identity ID</FieldLabel><TextInput id="archive-identity-id" value={identityId} onChange={(event) => setIdentityId(event.target.value)} /></div>
              <OffsetField label="identity offset" value={identityOffset} onChange={setIdentityOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("author identity一覧", () => archiveApi.listAuthorIdentities(integratedProjectId, 100, numeric(identityOffset)))}>identity一覧</Button>
              <Button type="button" disabled={!workflowReady || !identityId || busy.length > 0} onClick={() => void execute("author identity detail", () => archiveApi.getAuthorIdentity(integratedProjectId, identityId))}>identity detail</Button>
            </div>
            <JsonRequest label="matching run request" value={matchingBody} onChange={setMatchingBody} buttonLabel="matchingを実行" disabled={!workflowReady || busy.length > 0} onSubmit={() => executeJson("matching run作成", matchingBody, (body) => archiveApi.createMatchingRun(integratedProjectId, body), (result) => setIdentifier(result, ["matching_run_id", "run_id", "id"], setMatchingRunId))} />
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-matching-id">matching run ID</FieldLabel><TextInput id="archive-matching-id" value={matchingRunId} onChange={(event) => setMatchingRunId(event.target.value)} /></div>
              <OffsetField label="matching offset" value={matchingOffset} onChange={setMatchingOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("matching run一覧", () => archiveApi.listMatchingRuns(integratedProjectId, 20, numeric(matchingOffset)))}>matching一覧</Button>
              <Button type="button" disabled={!workflowReady || !matchingRunId || busy.length > 0} onClick={() => void execute("matching run detail", () => archiveApi.getMatchingRun(integratedProjectId, matchingRunId))}>matching detail</Button>
            </div>
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-classification-coverage">article coverage</FieldLabel><select id="archive-classification-coverage" className="field-control" value={articleCoverage} onChange={(event) => setArticleCoverage(event.target.value)}><option value="complete">complete</option><option value="partial">partial</option><option value="unknown">unknown</option></select></div>
              <Button type="button" disabled={!workflowReady || !identityId || !matchingRunId || busy.length > 0} onClick={() => void execute("classification run作成", () => archiveApi.createClassificationRun(integratedProjectId, { author_identity_id: identityId, matching_run_id: matchingRunId, article_coverage: articleCoverage }), (result) => setIdentifier(result, ["classification_run_id", "run_id", "id"], setClassificationRunId))}>classificationを実行</Button>
              <OffsetField label="classification offset" value={classificationOffset} onChange={setClassificationOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("classification run一覧", () => archiveApi.listClassificationRuns(integratedProjectId, 20, numeric(classificationOffset)))}>classification一覧</Button>
              <div className="field-group"><FieldLabel htmlFor="archive-classification-id">classification run ID</FieldLabel><TextInput id="archive-classification-id" value={classificationRunId} onChange={(event) => setClassificationRunId(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !classificationRunId || busy.length > 0} onClick={() => void execute("classification run detail", () => archiveApi.getClassificationRun(integratedProjectId, classificationRunId))}>classification detail</Button>
            </div>
          </Card>
        </section>

        <section className="archive-step" aria-labelledby="archive-step-semantic">
          <StepHeading number="3" id="archive-step-semantic" title="semantic task・外部判定レビュー" />
          <Card>
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-semantic-subjects">taskに含めるsubject key（1行に1つ、最大20件）</FieldLabel><textarea id="archive-semantic-subjects" className="field-control" rows={3} value={subjectKeys} onChange={(event) => setSubjectKeys(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !classificationRunId || !subjectKeys.trim() || busy.length > 0} onClick={() => void execute("semantic task作成", () => archiveApi.createSemanticTasks(integratedProjectId, { classification_run_id: classificationRunId, subject_keys: subjectKeys.split(/\r?\n/).map((key) => key.trim()).filter(Boolean), context_window: 2, agent_profile: "external-agent-v1" }), (result) => setIdentifier(result, ["task_id", "id"], (value) => setSemanticTaskId(value)))}>taskを作成</Button>
              <Button type="button" disabled={!workflowReady || !classificationRunId || busy.length > 0} onClick={() => void execute("semantic task page", () => archiveApi.listSemanticTasks(integratedProjectId, classificationRunId, 50, numeric(semanticTaskOffset)))}>task一覧（1 page）</Button>
              <OffsetField label="task一覧 offset" value={semanticTaskOffset} onChange={setSemanticTaskOffset} />
            </div>
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-semantic-task-id">semantic task ID</FieldLabel><TextInput id="archive-semantic-task-id" type="number" value={semanticTaskId} onChange={(event) => setSemanticTaskId(event.target.value)} /></div>
              <OffsetField label="本文offset（code point）" value={semanticBodyOffset} onChange={setSemanticBodyOffset} />
              <Button type="button" disabled={!workflowReady || !classificationRunId || !positiveNumber(semanticTaskId) || busy.length > 0} onClick={() => void execute("semantic task body slice", () => archiveApi.getSemanticTask(integratedProjectId, Number(semanticTaskId), classificationRunId, numeric(semanticBodyOffset), 1000))}>本文sliceを取得（最大1000文字）</Button>
            </div>
            <JsonRequest label="外部判定結果（evidence_refsを含むREST request JSON）" value={semanticResultsBody} onChange={setSemanticResultsBody} buttonLabel="semantic resultsを提出" disabled={!workflowReady || busy.length > 0} onSubmit={() => executeJson("semantic results提出", semanticResultsBody, (body) => archiveApi.submitSemanticResults(integratedProjectId, body))} />
            <div className="archive-inline-fields">
              <OffsetField label="semantic results offset" value={semanticResultOffset} onChange={setSemanticResultOffset} />
              <Button type="button" disabled={!workflowReady || !classificationRunId || busy.length > 0} onClick={() => void execute("semantic results一覧", () => archiveApi.listSemanticResults(integratedProjectId, classificationRunId, { limit: 50, offset: numeric(semanticResultOffset) }))}>results一覧</Button>
            </div>
            <p className="helper-text">この画面は外部LLMを呼びません。partial、unknown、hold、evidence refsを含む入力とREST応答をそのまま確認できます。</p>
          </Card>
        </section>

        <section className="archive-step" aria-labelledby="archive-step-curation">
          <StepHeading number="4" id="archive-step-curation" title="curation候補・明示採否・手動照合" />
          <Card>
            <JsonRequest label="curation作成 request（選択したtask/result/revision）" value={curationSelectionBody} onChange={setCurationSelectionBody} buttonLabel="curationを作成" disabled={!workflowReady || busy.length > 0} onSubmit={() => executeJson("curation作成", curationSelectionBody, (body) => archiveApi.createCuration(integratedProjectId, body), (result) => { setIdentifier(result, ["curation_id", "id"], setCurationId); syncCurationRevisions(result); })} />
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-curation-id">curation ID</FieldLabel><TextInput id="archive-curation-id" value={curationId} onChange={(event) => setCurationId(event.target.value)} /></div>
              <div className="field-group"><FieldLabel htmlFor="archive-curation-revision">curation expected revision（画面状態）</FieldLabel><TextInput id="archive-curation-revision" type="number" min="0" value={curationRevision} onChange={(event) => setCurationRevision(event.target.value)} /></div>
              <OffsetField label="curation一覧 offset" value={curationListOffset} onChange={setCurationListOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("curation一覧", () => archiveApi.listCurations(integratedProjectId, 100, numeric(curationListOffset)))}>curation一覧</Button>
              <Button type="button" disabled={!workflowReady || !curationId || busy.length > 0} onClick={() => void execute("curation detail", refreshCuration)}>curation detail・revision再取得</Button>
              <OffsetField label="candidate offset" value={candidateOffset} onChange={setCandidateOffset} />
              <Button type="button" disabled={!workflowReady || !curationId || busy.length > 0} onClick={() => void execute("curation candidates page", () => archiveApi.listCurationCandidates(integratedProjectId, curationId, 100, numeric(candidateOffset)))}>candidate pageを取得</Button>
            </div>
            <JsonRequest label="候補の明示採否（decision: adopt / exclude / hold / undecided、evidence_refs）" value={decisionBody} onChange={setDecisionBody} buttonLabel="expected revision付きで採否を記録" disabled={!workflowReady || !curationId || busy.length > 0} onSubmit={() => executeJson("curation decisions適用", decisionBody, (body) => archiveApi.applyCurationDecisions(integratedProjectId, curationId, { ...body, expected_revision: numeric(curationRevision) }), (result) => setIdentifier(result, ["revision", "current_revision"], (value) => setCurationRevision(value)), refreshCuration)} />
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-history-subject">candidate history subject_key</FieldLabel><TextInput id="archive-history-subject" value={historySubjectKey} onChange={(event) => setHistorySubjectKey(event.target.value)} /></div>
              <OffsetField label="candidate history offset" value={candidateHistoryOffset} onChange={setCandidateHistoryOffset} />
              <Button type="button" disabled={!workflowReady || !curationId || !historySubjectKey || busy.length > 0} onClick={() => void execute("candidate decision history", () => archiveApi.getCurationCandidateHistory(integratedProjectId, curationId, historySubjectKey, 100, numeric(candidateHistoryOffset)))}>decision history</Button>
            </div>
            <JsonRequest label="manual match decisions（expected revisionはmanual revision画面状態から送信）" value={manualMatchBody} onChange={setManualMatchBody} buttonLabel="manual match decisionsを適用" disabled={!workflowReady || !curationId || busy.length > 0} onSubmit={() => executeJson("manual match decisions適用", manualMatchBody, (body) => archiveApi.applyManualMatchDecisions(integratedProjectId, curationId, { ...body, expected_revision: numeric(manualRevision) }), (result) => setIdentifier(result, ["revision"], (value) => setManualRevision(value)), refreshCuration)} />
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-manual-parse-run">article parse run ID</FieldLabel><TextInput id="archive-manual-parse-run" value={manualParseRunId} onChange={(event) => setManualParseRunId(event.target.value)} /></div>
              <div className="field-group"><FieldLabel htmlFor="archive-manual-post-ordinal">article post ordinal</FieldLabel><TextInput id="archive-manual-post-ordinal" type="number" min="1" value={manualPostOrdinal} onChange={(event) => setManualPostOrdinal(event.target.value)} /></div>
              <div className="field-group"><FieldLabel htmlFor="archive-manual-revision">manual match expected revision（画面状態）</FieldLabel><TextInput id="archive-manual-revision" type="number" min="0" value={manualRevision} onChange={(event) => setManualRevision(event.target.value)} /></div>
              <OffsetField label="manual history offset" value={manualHistoryOffset} onChange={setManualHistoryOffset} />
              <Button type="button" disabled={!workflowReady || !curationId || !manualParseRunId || busy.length > 0} onClick={() => void execute("manual match resolution", () => archiveApi.getManualMatchResolution(integratedProjectId, curationId, manualParseRunId, Number(manualPostOrdinal), numeric(manualRevision)))}>manual resolution</Button>
              <Button type="button" disabled={!workflowReady || !curationId || !manualParseRunId || busy.length > 0} onClick={() => void execute("manual match history", () => archiveApi.getManualMatchHistory(integratedProjectId, curationId, manualParseRunId, Number(manualPostOrdinal), 100, numeric(manualHistoryOffset)))}>manual history</Button>
            </div>
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-snapshot-order">確定順のsubject key（1行に1つ）</FieldLabel><textarea id="archive-snapshot-order" className="field-control" rows={3} value={orderedSubjectKeys} onChange={(event) => setOrderedSubjectKeys(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !curationId || busy.length > 0} onClick={() => void execute("immutable curation snapshot作成", () => archiveApi.createCurationSnapshot(integratedProjectId, curationId, { expected_revision: numeric(curationRevision), ordered_subject_keys: orderedSubjectKeys.split(/\r?\n/).map((key) => key.trim()).filter(Boolean) }), (result) => setIdentifier(result, ["curation_snapshot_id", "snapshot_id", "id"], (value) => setSnapshotId(value)), refreshCuration)}>順序を確定してsnapshot作成</Button>
              <div className="field-group"><FieldLabel htmlFor="archive-snapshot-id">curation snapshot ID</FieldLabel><TextInput id="archive-snapshot-id" type="number" min="1" value={snapshotId} onChange={(event) => setSnapshotId(event.target.value)} /></div>
              <OffsetField label="curation snapshot offset" value={curationSnapshotOffset} onChange={setCurationSnapshotOffset} />
              <Button type="button" disabled={!workflowReady || !curationId || busy.length > 0} onClick={() => void execute("curation snapshot一覧", () => archiveApi.listCurationSnapshots(integratedProjectId, curationId, 50, numeric(curationSnapshotOffset)))}>snapshot一覧</Button>
              <Button type="button" disabled={!workflowReady || !positiveNumber(snapshotId) || busy.length > 0} onClick={() => void execute("curation snapshot detail", () => archiveApi.getCurationSnapshot(integratedProjectId, Number(snapshotId)))}>snapshot detail</Button>
            </div>
          </Card>
        </section>

        <section className="archive-step" aria-labelledby="archive-step-restore">
          <StepHeading number="5" id="archive-step-restore" title="episode restore・NovelExport v1 preview" />
          <Card>
            <JsonRequest label="restoreのepisodes/items選択（明示入力）" value={restoreBody} onChange={setRestoreBody} buttonLabel="指定したsnapshotからrestoreを作成" disabled={!workflowReady || busy.length > 0} onSubmit={() => executeJson("episode restore作成", restoreBody, (body) => archiveApi.createEpisodeRestore(integratedProjectId, { ...body, curation_id: curationId, snapshot_id: numeric(snapshotId), manual_match_revision: numeric(manualRevision) }), (result) => { setIdentifier(result, ["restore_id", "id"], setRestoreId); setIdentifier(result, ["revision", "restore_revision"], (value) => setRestoreRevision(value)); })} />
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-restore-id">restore ID</FieldLabel><TextInput id="archive-restore-id" value={restoreId} onChange={(event) => setRestoreId(event.target.value)} /></div>
              <div className="field-group"><FieldLabel htmlFor="archive-restore-revision">restore revision</FieldLabel><TextInput id="archive-restore-revision" type="number" min="1" value={restoreRevision} onChange={(event) => setRestoreRevision(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !restoreId || !positiveNumber(restoreRevision) || busy.length > 0} onClick={() => void execute("episode restore detail", () => archiveApi.getEpisodeRestore(integratedProjectId, restoreId, Number(restoreRevision)))}>restore detail</Button>
              <div className="field-group"><FieldLabel htmlFor="archive-export-episode-id">preview episode ID</FieldLabel><TextInput id="archive-export-episode-id" type="number" min="1" value={restoreEpisodeId} onChange={(event) => setRestoreEpisodeId(event.target.value)} /></div>
            </div>
            <div className="archive-inline-fields">
              <OffsetField label="item_offset" value={exportItemOffset} onChange={setExportItemOffset} />
              <OffsetField label="body_offset" value={exportBodyOffset} onChange={setExportBodyOffset} />
              <div className="field-group"><FieldLabel htmlFor="archive-export-limit">item_limit（最大50）</FieldLabel><TextInput id="archive-export-limit" type="number" min="1" max="50" value={exportItemLimit} onChange={(event) => setExportItemLimit(event.target.value)} /></div>
              <div className="field-group"><FieldLabel htmlFor="archive-export-budget">byte_budget（1024–61440）</FieldLabel><TextInput id="archive-export-budget" type="number" min="1024" max="61440" value={exportByteBudget} onChange={(event) => setExportByteBudget(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !restoreId || !positiveNumber(restoreEpisodeId) || busy.length > 0} onClick={() => void execute("NovelExport v1 bounded preview", () => archiveApi.getEpisodeExportPage(integratedProjectId, restoreId, Number(restoreEpisodeId), { revision: Number(restoreRevision), item_offset: numeric(exportItemOffset), body_offset: numeric(exportBodyOffset), item_limit: numeric(exportItemLimit), byte_budget: numeric(exportByteBudget) }))}>preview pageを取得</Button>
            </div>
            <p className="helper-text">各クリックでRESTの1 pageだけ取得します。応答内のnext cursorを確認してからoffsetを進めてください。</p>
          </Card>
        </section>

        <section className="archive-step" aria-labelledby="archive-step-adoption">
          <StepHeading number="6" id="archive-step-adoption" title="Novel-owned source snapshot・target draftへの明示採用" />
          <Card>
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-source-restore-id">captureするrestore ID</FieldLabel><TextInput id="archive-source-restore-id" value={restoreId} onChange={(event) => setRestoreId(event.target.value)} /></div>
              <div className="field-group"><FieldLabel htmlFor="archive-source-restore-revision">restore revision</FieldLabel><TextInput id="archive-source-restore-revision" type="number" min="1" value={restoreRevision} onChange={(event) => setRestoreRevision(event.target.value)} /></div>
              <div className="field-group"><FieldLabel htmlFor="archive-source-episode">source episode ID</FieldLabel><TextInput id="archive-source-episode" type="number" min="1" value={restoreEpisodeId} onChange={(event) => setRestoreEpisodeId(event.target.value)} /></div>
              <Button type="button" disabled={!workflowReady || !restoreId || !positiveNumber(restoreEpisodeId) || busy.length > 0} onClick={() => void execute("Novel-owned source snapshot capture", () => archiveApi.captureSourceSnapshot(integratedProjectId, { restore_id: restoreId, restore_revision: numeric(restoreRevision), episode_id: numeric(restoreEpisodeId) }), (result) => setIdentifier(result, ["snapshot_id", "source_snapshot_id", "id"], setSourceSnapshotId))}>source snapshotをcapture</Button>
            </div>
            <div className="archive-inline-fields">
              <div className="field-group"><FieldLabel htmlFor="archive-source-snapshot-id">source snapshot ID</FieldLabel><TextInput id="archive-source-snapshot-id" value={sourceSnapshotId} onChange={(event) => setSourceSnapshotId(event.target.value)} /></div>
              <OffsetField label="snapshot一覧 offset" value={snapshotPageOffset} onChange={setSnapshotPageOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("source snapshot一覧", () => archiveApi.listSourceSnapshots(integratedProjectId, 100, numeric(snapshotPageOffset)))}>snapshot一覧を取得</Button>
              <Button type="button" disabled={!workflowReady || !sourceSnapshotId || busy.length > 0} onClick={() => void execute("source snapshot detail", () => archiveApi.getSourceSnapshot(integratedProjectId, sourceSnapshotId))}>snapshot detail</Button>
            </div>
            <div className="archive-inline-fields">
              <OffsetField label="content item_offset" value={contentItemOffset} onChange={setContentItemOffset} />
              <OffsetField label="content body_offset" value={contentBodyOffset} onChange={setContentBodyOffset} />
              <Button type="button" disabled={!workflowReady || !sourceSnapshotId || busy.length > 0} onClick={() => void execute("source snapshot content bounded page", () => archiveApi.getSourceSnapshotContentPage(integratedProjectId, sourceSnapshotId, { item_offset: numeric(contentItemOffset), body_offset: numeric(contentBodyOffset), item_limit: 50, byte_budget: 48000 }))}>content pageを取得</Button>
              <OffsetField label="adoption history offset" value={adoptionOffset} onChange={setAdoptionOffset} />
              <Button type="button" disabled={!workflowReady || busy.length > 0} onClick={() => void execute("source adoption receipts", () => archiveApi.listSourceAdoptions(integratedProjectId, 100, numeric(adoptionOffset)))}>採用履歴を取得</Button>
            </div>

            <div className="archive-adoption-panel">
              <h3>target draftを選択して採用</h3>
              {outlineQuery.isPending && <p role="status">Novel episode一覧を読み込み中…</p>}
              {outlineQuery.isError && <p role="alert">Novel episode一覧を取得できません。</p>}
              <div className="field-group">
                <FieldLabel htmlFor="archive-target-episode">同じNovel project内のtarget episode</FieldLabel>
                <select id="archive-target-episode" className="field-control" disabled={!novelTargetReady} value={targetEpisodeId} onChange={(event) => { setTargetEpisodeId(event.target.value); setAdoptionVerification(""); }}>
                  <option value="">episodeを選択してください</option>
                  {episodes.map((episode) => <option key={episode.id} value={episode.id}>{episode.title} · episode {episode.id}</option>)}
                </select>
              </div>
              {selectedEpisode && <p className="helper-text">target: {selectedEpisode.title}（episode {selectedEpisode.id}）</p>}
              {draftQuery.isPending && targetEpisodeId && <p role="status">target draftを読み込み中…</p>}
              {draftQuery.isError && <p role="alert">target draftを取得できません。</p>}
              {draftQuery.data ? <p className="archive-draft-identity">現在のdraft ID <strong>{draftQuery.data.id}</strong> / revision <strong>{draftQuery.data.revision}</strong></p> : targetEpisodeId && !draftQuery.isPending && !draftQuery.isError ? <p className="helper-text">このepisodeには既存draftがありません。採用には既存draftのIDとrevisionが必要です。</p> : null}
              <div className="field-group"><FieldLabel htmlFor="archive-adoption-reason">採用理由</FieldLabel><TextInput id="archive-adoption-reason" value={adoptionReason} onChange={(event) => setAdoptionReason(event.target.value)} /></div>
              <label className="archive-check"><input type="checkbox" checked={includeHtml} onChange={(event) => setIncludeHtml(event.target.checked)} /> HTML本文を明示的に変更する</label>
              {includeHtml && <div className="field-group"><FieldLabel htmlFor="archive-adoption-html">採用するHTML本文</FieldLabel><textarea id="archive-adoption-html" className="field-control" rows={8} value={adoptionHtml} onChange={(event) => setAdoptionHtml(event.target.value)} /></div>}
              <label className="archive-check"><input type="checkbox" checked={includeMetadata} onChange={(event) => setIncludeMetadata(event.target.checked)} /> metadata_updatesを明示的に送信する</label>
              {includeMetadata && <div className="field-group"><FieldLabel htmlFor="archive-adoption-metadata">metadata_updates JSON</FieldLabel><textarea id="archive-adoption-metadata" className="field-control" rows={4} value={metadataJson} onChange={(event) => setMetadataJson(event.target.value)} /></div>}
              <div className="field-group"><FieldLabel htmlFor="archive-source-agent">source_agent（任意）</FieldLabel><TextInput id="archive-source-agent" value={sourceAgent} onChange={(event) => setSourceAgent(event.target.value)} /></div>
              <Button type="button" disabled={!novelTargetReady || !sourceSnapshotId || !targetEpisodeId || !draftQuery.data || !adoptionReason.trim() || busy.length > 0} onClick={() => {
                const draft = draftQuery.data;
                if (!draft) return;
                let metadataUpdates: unknown;
                if (includeMetadata) {
                  try { metadataUpdates = parseObject(metadataJson); }
                  catch (caught) { setLocalError(caught instanceof Error ? caught.message : "metadata_updates JSONを確認してください。"); return; }
                }
                const body: ArchiveRecord = {
                  episode_id: Number(targetEpisodeId),
                  expected_draft_id: draft.id,
                  expected_revision: draft.revision,
                  reason: adoptionReason,
                  ...(includeHtml ? { html: adoptionHtml } : {}),
                  ...(includeMetadata ? { metadata_updates: metadataUpdates } : {}),
                  ...(sourceAgent.trim() ? { source_agent: sourceAgent.trim() } : {}),
                };
                void execute("source snapshotをtarget draftへ採用", async () => {
                  const response = await archiveApi.adoptSourceSnapshot(integratedProjectId, sourceSnapshotId, body);
                  const refreshed = await fetchFreshLatestDocument(projectId, Number(targetEpisodeId));
                  if (includeHtml) {
                    setAdoptionVerification(refreshed && refreshed.revision > draft.revision ? `明示HTML採用後にdraft revisionが${draft.revision}から${refreshed.revision}へ更新されました。` : "採用応答後のdraft revisionを確認してください。");
                  } else {
                    const sameDocument = refreshed?.revision === draft.revision && JSON.stringify(refreshed.content) === JSON.stringify(draft.content);
                    setAdoptionVerification(sameDocument ? "snapshot採用のみを記録しました。draft ID・revision・本文は変わっていません。" : "snapshot採用後にdraft状態が変化しました。最新draftを確認してください。");
                  }
                  return response;
                }, undefined, () => fetchFreshLatestDocument(projectId, Number(targetEpisodeId)));
              }}>snapshotを明示採用</Button>
              {adoptionVerification && <p role="status">{adoptionVerification}</p>}
            </div>
          </Card>
        </section>

        {busy && <p role="status" className="archive-busy">{busy}…</p>}
        {notice && <p role="status" className="archive-notice">{notice}</p>}
        {localError && <p role="alert">入力エラー: {localError}</p>}
        {error && (
          <section className="card archive-error-card">
            <h2>REST操作に失敗しました</h2>
            <p role="alert"><strong>{error.code}</strong> · HTTP {error.status}: {error.message}</p>
            <JsonView value={error.details} />
            {error.code === "VERSION_CONFLICT" && conflictRefresh && (
              <div className="archive-conflict-actions">
                <p>自動再書込は行っていません。最新状態を再取得し、内容を確認してください。</p>
                <Button type="button" variant="secondary" disabled={conflictRefreshBusy} onClick={() => void refreshConflict()}>{conflictRefreshBusy ? "再取得中…" : "最新状態を再取得"}</Button>
              </div>
            )}
          </section>
        )}
        {output && (
          <section className="card archive-result-card">
            <div className="archive-result-heading"><h2>{output.label}</h2><Button type="button" variant="ghost" onClick={() => setOutput(null)}>結果を閉じる</Button></div>
            <PageNavigation
              output={output}
              sourceOffset={numeric(sourceOffset)}
              captureOffset={numeric(captureOffset)}
              parseRunOffset={numeric(parseRunOffset)}
              identityOffset={numeric(identityOffset)}
              matchingOffset={numeric(matchingOffset)}
              classificationOffset={numeric(classificationOffset)}
              semanticTaskOffset={numeric(semanticTaskOffset)}
              semanticResultOffset={numeric(semanticResultOffset)}
              candidateOffset={numeric(candidateOffset)}
              curationListOffset={numeric(curationListOffset)}
              candidateHistoryOffset={numeric(candidateHistoryOffset)}
              manualHistoryOffset={numeric(manualHistoryOffset)}
              curationSnapshotOffset={numeric(curationSnapshotOffset)}
              snapshotPageOffset={numeric(snapshotPageOffset)}
              adoptionOffset={numeric(adoptionOffset)}
              onNextList={(kind, nextOffset) => {
                if (kind === "sources") {
                  setSourceOffset(String(nextOffset));
                  void execute("source一覧", () => archiveApi.listSources(integratedProjectId, 100, nextOffset));
                } else if (kind === "captures") {
                  setCaptureOffset(String(nextOffset));
                  void execute("capture一覧", () => archiveApi.listCaptures(integratedProjectId, { limit: 100, offset: nextOffset }));
                } else if (kind === "parse-runs") {
                  setParseRunOffset(String(nextOffset));
                  void execute("parse run一覧", () => archiveApi.listParseRuns(integratedProjectId, 100, nextOffset));
                } else if (kind === "identities") {
                  setIdentityOffset(String(nextOffset));
                  void execute("author identity一覧", () => archiveApi.listAuthorIdentities(integratedProjectId, 100, nextOffset));
                } else if (kind === "matching-runs") {
                  setMatchingOffset(String(nextOffset));
                  void execute("matching run一覧", () => archiveApi.listMatchingRuns(integratedProjectId, 20, nextOffset));
                } else if (kind === "classification-runs") {
                  setClassificationOffset(String(nextOffset));
                  void execute("classification run一覧", () => archiveApi.listClassificationRuns(integratedProjectId, 20, nextOffset));
                } else if (kind === "semantic-tasks") {
                  setSemanticTaskOffset(String(nextOffset));
                  void execute("semantic task page", () => archiveApi.listSemanticTasks(integratedProjectId, classificationRunId, 50, nextOffset));
                } else if (kind === "semantic-results") {
                  setSemanticResultOffset(String(nextOffset));
                  void execute("semantic results一覧", () => archiveApi.listSemanticResults(integratedProjectId, classificationRunId, { limit: 50, offset: nextOffset }));
                } else if (kind === "curations") {
                  setCurationListOffset(String(nextOffset));
                  void execute("curation一覧", () => archiveApi.listCurations(integratedProjectId, 100, nextOffset));
                } else if (kind === "curation-candidates") {
                  setCandidateOffset(String(nextOffset));
                  void execute("curation candidates page", () => archiveApi.listCurationCandidates(integratedProjectId, curationId, 100, nextOffset));
                } else if (kind === "candidate-history") {
                  setCandidateHistoryOffset(String(nextOffset));
                  void execute("candidate decision history", () => archiveApi.getCurationCandidateHistory(integratedProjectId, curationId, historySubjectKey, 100, nextOffset));
                } else if (kind === "manual-history") {
                  setManualHistoryOffset(String(nextOffset));
                  void execute("manual match history", () => archiveApi.getManualMatchHistory(integratedProjectId, curationId, manualParseRunId, Number(manualPostOrdinal), 100, nextOffset));
                } else if (kind === "curation-snapshots") {
                  setCurationSnapshotOffset(String(nextOffset));
                  void execute("curation snapshot一覧", () => archiveApi.listCurationSnapshots(integratedProjectId, curationId, 50, nextOffset));
                } else {
                  if (kind === "source-snapshots") {
                    setSnapshotPageOffset(String(nextOffset));
                    void execute("source snapshot一覧", () => archiveApi.listSourceSnapshots(integratedProjectId, 100, nextOffset));
                  } else {
                    setAdoptionOffset(String(nextOffset));
                    void execute("source adoption receipts", () => archiveApi.listSourceAdoptions(integratedProjectId, 100, nextOffset));
                  }
                }
              }}
              onNextBody={(nextOffset) => {
                if (output.label === "parse run bounded page") {
                  setParseBodyOffset(String(nextOffset));
                  void execute(output.label, () => archiveApi.getParseRun(integratedProjectId, parseRunId, { limit: 100, offset: numeric(parseOffset), body_offset: nextOffset, body_chars: numeric(parseBodyChars) }));
                } else {
                  setSemanticBodyOffset(String(nextOffset));
                  void execute(output.label, () => archiveApi.getSemanticTask(integratedProjectId, Number(semanticTaskId), classificationRunId, nextOffset, 1000));
                }
              }}
              onNextNovel={(itemOffset, bodyOffset) => {
                if (output.label === "NovelExport v1 bounded preview") {
                  setExportItemOffset(String(itemOffset));
                  setExportBodyOffset(String(bodyOffset));
                  void execute(output.label, () => archiveApi.getEpisodeExportPage(integratedProjectId, restoreId, Number(restoreEpisodeId), { revision: numeric(restoreRevision), item_offset: itemOffset, body_offset: bodyOffset, item_limit: numeric(exportItemLimit), byte_budget: numeric(exportByteBudget) }));
                } else {
                  setContentItemOffset(String(itemOffset));
                  setContentBodyOffset(String(bodyOffset));
                  void execute(output.label, () => archiveApi.getSourceSnapshotContentPage(integratedProjectId, sourceSnapshotId, { item_offset: itemOffset, body_offset: bodyOffset, item_limit: 50, byte_budget: 48000 }));
                }
              }}
            />
            <JsonView value={output.value} />
          </section>
        )}
      </div>
    </AppShell>
  );
}

function StepHeading({ number, id, title }: { number: string; id: string; title: string }) {
  return <h2 className="archive-step-heading" id={id}><span>{number}</span>{title}</h2>;
}

function SummaryField({ label, value }: { label: string; value: string }) {
  return <div><dt>{label}</dt><dd>{value}</dd></div>;
}

function OffsetField({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return <div className="field-group"><FieldLabel htmlFor={`offset-${slugify(label)}`}>{label}</FieldLabel><TextInput id={`offset-${slugify(label)}`} type="number" min="0" value={value} onChange={(event) => onChange(event.target.value)} /></div>;
}

function JsonRequest({
  label,
  value,
  onChange,
  buttonLabel,
  disabled,
  onSubmit,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  buttonLabel: string;
  disabled: boolean;
  onSubmit: () => void;
}) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSubmit();
  }
  return (
    <form className="archive-json-form" onSubmit={submit}>
      <div className="field-group"><FieldLabel htmlFor={`json-${slugify(label)}`}>{label}</FieldLabel><textarea id={`json-${slugify(label)}`} className="field-control" rows={7} spellCheck={false} value={value} onChange={(event) => onChange(event.target.value)} /></div>
      <Button type="submit" disabled={disabled}>{buttonLabel}</Button>
    </form>
  );
}

function JsonView({ value }: { value: unknown }) {
  return <pre className="archive-json-view">{JSON.stringify(value, null, 2) ?? "null"}</pre>;
}

function PageNavigation({
  output,
  sourceOffset,
  captureOffset,
  parseRunOffset,
  identityOffset,
  matchingOffset,
  classificationOffset,
  semanticTaskOffset,
  semanticResultOffset,
  candidateOffset,
  curationListOffset,
  candidateHistoryOffset,
  manualHistoryOffset,
  curationSnapshotOffset,
  snapshotPageOffset,
  adoptionOffset,
  onNextList,
  onNextBody,
  onNextNovel,
}: {
  output: Output;
  sourceOffset: number;
  captureOffset: number;
  parseRunOffset: number;
  identityOffset: number;
  matchingOffset: number;
  classificationOffset: number;
  semanticTaskOffset: number;
  semanticResultOffset: number;
  candidateOffset: number;
  curationListOffset: number;
  candidateHistoryOffset: number;
  manualHistoryOffset: number;
  curationSnapshotOffset: number;
  snapshotPageOffset: number;
  adoptionOffset: number;
  onNextList: (kind: "sources" | "captures" | "parse-runs" | "identities" | "matching-runs" | "classification-runs" | "semantic-tasks" | "semantic-results" | "curations" | "curation-candidates" | "candidate-history" | "manual-history" | "curation-snapshots" | "source-snapshots" | "source-adoptions", offset: number) => void;
  onNextBody: (offset: number) => void;
  onNextNovel: (itemOffset: number, bodyOffset: number) => void;
}) {
  const page = pageInfo(output.value);
  const pageSettings: Record<string, { kind: "sources" | "captures" | "parse-runs" | "identities" | "matching-runs" | "classification-runs" | "semantic-tasks" | "semantic-results" | "curations" | "curation-candidates" | "candidate-history" | "manual-history" | "curation-snapshots" | "source-snapshots" | "source-adoptions"; offset: number }> = {
    "source一覧": { kind: "sources", offset: sourceOffset },
    "capture一覧": { kind: "captures", offset: captureOffset },
    "parse run一覧": { kind: "parse-runs", offset: parseRunOffset },
    "author identity一覧": { kind: "identities", offset: identityOffset },
    "matching run一覧": { kind: "matching-runs", offset: matchingOffset },
    "classification run一覧": { kind: "classification-runs", offset: classificationOffset },
    "semantic task page": { kind: "semantic-tasks", offset: semanticTaskOffset },
    "semantic results一覧": { kind: "semantic-results", offset: semanticResultOffset },
    "curation一覧": { kind: "curations", offset: curationListOffset },
    "curation candidates page": { kind: "curation-candidates", offset: candidateOffset },
    "candidate decision history": { kind: "candidate-history", offset: candidateHistoryOffset },
    "manual match history": { kind: "manual-history", offset: manualHistoryOffset },
    "curation snapshot一覧": { kind: "curation-snapshots", offset: curationSnapshotOffset },
    "source snapshot一覧": { kind: "source-snapshots", offset: snapshotPageOffset },
    "source adoption receipts": { kind: "source-adoptions", offset: adoptionOffset },
  };
  const listPage = pageSettings[output.label];
  const nextOffset = listPage && page && page.items.length > 0 && listPage.offset + page.items.length < page.total
    ? listPage.offset + page.items.length
    : null;
  const nextBody = output.label === "parse run bounded page" || output.label === "semantic task body slice"
    ? readNextBodyOffset(output.value)
    : null;
  const nextCursor = output.label === "NovelExport v1 bounded preview" || output.label === "source snapshot content bounded page"
    ? readNovelCursor(output.value)
    : null;
  if (listPage && page) {
    return (
      <div className="archive-page-navigation">
        <span>offset {listPage.offset} · {page.items.length}件表示 · total {page.total}</span>
        {nextOffset !== null ? <Button type="button" variant="secondary" onClick={() => onNextList(listPage.kind, nextOffset)}>次のpageへ（offset {nextOffset}）</Button> : <span>次のpageはありません</span>}
      </div>
    );
  }
  if (nextBody !== null) {
    return <div className="archive-page-navigation"><span>本文の次offset: {nextBody}</span><Button type="button" variant="secondary" onClick={() => onNextBody(nextBody)}>次の本文sliceを取得（offset {nextBody}）</Button></div>;
  }
  if (nextCursor) {
    return <div className="archive-page-navigation"><span>server next cursor: item_offset {nextCursor.item_offset} / body_offset {nextCursor.body_offset}</span><Button type="button" variant="secondary" onClick={() => onNextNovel(nextCursor.item_offset, nextCursor.body_offset)}>次のbounded pageを取得</Button></div>;
  }
  if (output.label === "NovelExport v1 bounded preview" || output.label === "source snapshot content bounded page") {
    return <p className="helper-text">このREST pageにnext_cursorはありません。表示済みpageで終端です。</p>;
  }
  return null;
}

function pageInfo(value: unknown): { total: number; items: unknown[] } | null {
  const result = unwrapResult(value);
  if (Array.isArray(result) && typeof result[0] === "number" && Array.isArray(result[1])) {
    return { total: result[0], items: result[1] };
  }
  if (isRecord(result) && typeof result.total === "number" && Array.isArray(result.items)) {
    return { total: result.total, items: result.items };
  }
  return null;
}

function readNextBodyOffset(value: unknown): number | null {
  const result = unwrapResult(value);
  if (!isRecord(result)) return null;
  if (typeof result.next_body_offset === "number") return result.next_body_offset;
  if (Array.isArray(result.posts)) {
    const post = result.posts.find((item) => isRecord(item) && typeof item.next_body_offset === "number");
    if (isRecord(post) && typeof post.next_body_offset === "number") return post.next_body_offset;
  }
  return null;
}

function readNovelCursor(value: unknown): { item_offset: number; body_offset: number } | null {
  const result = unwrapResult(value);
  if (!isRecord(result) || !isRecord(result.next_cursor)) return null;
  const itemOffset = result.next_cursor.item_offset;
  const bodyOffset = result.next_cursor.body_offset;
  return typeof itemOffset === "number" && typeof bodyOffset === "number"
    ? { item_offset: itemOffset, body_offset: bodyOffset }
    : null;
}

function unwrapResult(value: unknown): unknown {
  return isRecord(value) && "result" in value ? value.result : value;
}

function flattenEpisodes(outline: OutlineView | undefined) {
  return outline?.chapters.flatMap((chapter) => chapter.episodes.map((entry) => entry.episode)) ?? [];
}

function findIdentifier(value: unknown, keys: string[]): string | null {
  const root = isRecord(value) && "result" in value ? value.result : value;
  if (!isRecord(root)) return null;
  for (const key of keys) {
    const candidate = root[key];
    if ((typeof candidate === "string" || typeof candidate === "number") && String(candidate).length > 0) return String(candidate);
  }
  return null;
}

function numeric(value: string): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed >= 0 ? Math.floor(parsed) : 0;
}

function positiveNumber(value: string): boolean {
  return Number.isFinite(Number(value)) && Number(value) > 0;
}

function slugify(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "field";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
