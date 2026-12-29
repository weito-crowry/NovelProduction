import { apiRequest } from "../../api/client";
import { ApiError } from "../../api/errors";

const apiBase = "/api/v1";

export interface IntegratedProject {
  integrated_project_id: string;
  novel_slug: string | null;
  archive_workspace_id: string | null;
  archive_project_uuid: string | null;
  created_at: string;
  updated_at: string;
}

export interface IntegratedProjectList {
  projects: IntegratedProject[];
}

export interface ArchiveResult<T = unknown> {
  integrated_project_id: string;
  workspace_id: string;
  project_uuid: string;
  result: T;
}

export type ArchiveRecord = Record<string, unknown>;
export type ArchiveQuery = Record<string, string | number | boolean | undefined>;

function queryPath(path: string, values: ArchiveQuery = {}): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined) query.set(key, String(value));
  }
  const suffix = query.toString();
  return suffix ? `${path}?${suffix}` : path;
}

function projectPath(projectId: string): string {
  return `${apiBase}/integrated-projects/${encodeURIComponent(projectId)}`;
}

function archivePath(projectId: string, suffix = ""): string {
  return `${projectPath(projectId)}/archive${suffix}`;
}

async function getArchive<T>(
  projectId: string,
  suffix: string,
  query?: ArchiveQuery,
): Promise<ArchiveResult<T>> {
  const response = await apiRequest<ArchiveResult<T>>(queryPath(archivePath(projectId, suffix), query));
  assertArchiveScope(projectId, response);
  return response;
}

async function postArchive<T>(
  projectId: string,
  suffix: string,
  body?: unknown,
): Promise<ArchiveResult<T>> {
  const response = await apiRequest<ArchiveResult<T>>(archivePath(projectId, suffix), {
    method: "POST",
    ...(body === undefined ? {} : { body }),
  });
  assertArchiveScope(projectId, response);
  return response;
}

function assertArchiveScope(projectId: string, response: ArchiveResult<unknown>): void {
  if (response.integrated_project_id !== projectId) {
    throw new ApiError(
      200,
      "PROTOCOL_ERROR",
      "The Archive API returned a response for a different integrated project.",
      projectId,
      { response_integrated_project_id: response.integrated_project_id },
    );
  }
}

export const archiveApi = {
  listIntegratedProjects(): Promise<IntegratedProjectList> {
    return apiRequest(`${apiBase}/integrated-projects`);
  },
  async getIntegratedProject(projectId: string): Promise<IntegratedProject> {
    const response = await apiRequest<IntegratedProject>(projectPath(projectId));
    if (response.integrated_project_id !== projectId) {
      throw new ApiError(
        200,
        "PROTOCOL_ERROR",
        "The Registry returned a different integrated project than the selected UUID.",
        projectId,
        { response_integrated_project_id: response.integrated_project_id },
      );
    }
    return response;
  },
  initialize(projectId: string): Promise<ArchiveResult<{ initialized_stores: string[] }>> {
    return postArchive(projectId, "/initialize");
  },
  listSources(projectId: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, "/sources", { limit, offset });
  },
  getSource(projectId: string, sourceId: string) {
    return getArchive<unknown>(projectId, `/sources/${encodeURIComponent(sourceId)}`);
  },
  listCaptures(projectId: string, query: { source_id?: string; limit?: number; offset?: number } = {}) {
    return getArchive<unknown>(projectId, "/captures", query);
  },
  getCapture(projectId: string, captureId: number) {
    return getArchive<unknown>(projectId, `/captures/${captureId}`);
  },
  acquireHttp(projectId: string, body: { url: string }) {
    return postArchive(projectId, "/sources/acquire-http", body);
  },
  acquireLocal(projectId: string, body: { source_root_index: number; relative_path: string }) {
    return postArchive(projectId, "/sources/acquire-local", body);
  },
  discoverSources(projectId: string, body: { seed_urls: string[]; max_targets: number }) {
    return postArchive(projectId, "/sources/discover", body);
  },
  parseCapture(projectId: string, captureId: number, body: { encoding_override?: string | null } = {}) {
    return postArchive(projectId, `/captures/${captureId}/parse`, body);
  },
  listParseRuns(projectId: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, "/parse-runs", { limit, offset });
  },
  getParseRun(projectId: string, runId: string, query: { limit?: number; offset?: number; body_offset?: number; body_chars?: number } = {}) {
    return getArchive<unknown>(projectId, `/parse-runs/${encodeURIComponent(runId)}`, query);
  },
  createAuthorIdentity(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/author-identities", body);
  },
  listAuthorIdentities(projectId: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, "/author-identities", { limit, offset });
  },
  getAuthorIdentity(projectId: string, identityId: string) {
    return getArchive<unknown>(projectId, `/author-identities/${encodeURIComponent(identityId)}`);
  },
  createMatchingRun(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/matching-runs", body);
  },
  listMatchingRuns(projectId: string, limit = 20, offset = 0) {
    return getArchive<unknown>(projectId, "/matching-runs", { limit, offset });
  },
  getMatchingRun(projectId: string, runId: string) {
    return getArchive<unknown>(projectId, `/matching-runs/${encodeURIComponent(runId)}`);
  },
  createClassificationRun(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/classification-runs", body);
  },
  listClassificationRuns(projectId: string, limit = 20, offset = 0) {
    return getArchive<unknown>(projectId, "/classification-runs", { limit, offset });
  },
  getClassificationRun(projectId: string, runId: string) {
    return getArchive<unknown>(projectId, `/classification-runs/${encodeURIComponent(runId)}`);
  },
  createSemanticTasks(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/semantic-tasks", body);
  },
  listSemanticTasks(projectId: string, classificationRunId: string, limit = 50, offset = 0) {
    return getArchive<unknown>(projectId, "/semantic-tasks", { classification_run_id: classificationRunId, limit, offset });
  },
  getSemanticTask(projectId: string, taskId: number, classificationRunId: string, bodyOffset = 0, bodyChars = 1000) {
    return getArchive<unknown>(projectId, `/semantic-tasks/${taskId}`, { classification_run_id: classificationRunId, body_offset: bodyOffset, body_chars: bodyChars });
  },
  submitSemanticResults(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/semantic-results", body);
  },
  listSemanticResults(projectId: string, classificationRunId: string, query: { task_id?: number; limit?: number; offset?: number } = {}) {
    return getArchive<unknown>(projectId, "/semantic-results", { classification_run_id: classificationRunId, ...query });
  },
  createCuration(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/curations", body);
  },
  listCurations(projectId: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, "/curations", { limit, offset });
  },
  getCuration(projectId: string, curationId: string) {
    return getArchive<unknown>(projectId, `/curations/${encodeURIComponent(curationId)}`);
  },
  listCurationCandidates(projectId: string, curationId: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, `/curations/${encodeURIComponent(curationId)}/candidates`, { limit, offset });
  },
  getCurationCandidateHistory(projectId: string, curationId: string, subjectKey: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, `/curations/${encodeURIComponent(curationId)}/candidates/${encodeURIComponent(subjectKey)}/history`, { limit, offset });
  },
  applyCurationDecisions(projectId: string, curationId: string, body: ArchiveRecord) {
    return postArchive(projectId, `/curations/${encodeURIComponent(curationId)}/decisions`, body);
  },
  applyManualMatchDecisions(projectId: string, curationId: string, body: ArchiveRecord) {
    return postArchive(projectId, `/curations/${encodeURIComponent(curationId)}/manual-match-decisions`, body);
  },
  getManualMatchResolution(projectId: string, curationId: string, parseRunId: string, postOrdinal: number, manualRevision?: number) {
    return getArchive<unknown>(projectId, `/curations/${encodeURIComponent(curationId)}/manual-matches/${encodeURIComponent(parseRunId)}/${postOrdinal}`, { manual_revision: manualRevision });
  },
  getManualMatchHistory(projectId: string, curationId: string, parseRunId: string, postOrdinal: number, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, `/curations/${encodeURIComponent(curationId)}/manual-matches/${encodeURIComponent(parseRunId)}/${postOrdinal}/history`, { limit, offset });
  },
  createCurationSnapshot(projectId: string, curationId: string, body: ArchiveRecord) {
    return postArchive(projectId, `/curations/${encodeURIComponent(curationId)}/snapshots`, body);
  },
  listCurationSnapshots(projectId: string, curationId: string, limit = 50, offset = 0) {
    return getArchive<unknown>(projectId, `/curations/${encodeURIComponent(curationId)}/snapshots`, { limit, offset });
  },
  getCurationSnapshot(projectId: string, snapshotId: number) {
    return getArchive<unknown>(projectId, `/curation-snapshots/${snapshotId}`);
  },
  createEpisodeRestore(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/episode-restores", body);
  },
  getEpisodeRestore(projectId: string, restoreId: string, revision: number) {
    return getArchive<unknown>(projectId, `/episode-restores/${encodeURIComponent(restoreId)}`, { revision });
  },
  getEpisodeExportPage(projectId: string, restoreId: string, episodeId: number, query: { revision: number; item_offset?: number; body_offset?: number; item_limit?: number; byte_budget?: number }) {
    return getArchive<unknown>(projectId, `/episode-restores/${encodeURIComponent(restoreId)}/episodes/${episodeId}/page`, query);
  },
  captureSourceSnapshot(projectId: string, body: ArchiveRecord) {
    return postArchive(projectId, "/source-snapshots", body);
  },
  listSourceSnapshots(projectId: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, "/source-snapshots", { limit, offset });
  },
  getSourceSnapshot(projectId: string, snapshotId: string) {
    return getArchive<unknown>(projectId, `/source-snapshots/${encodeURIComponent(snapshotId)}`);
  },
  getSourceSnapshotContentPage(projectId: string, snapshotId: string, query: { item_offset?: number; body_offset?: number; item_limit?: number; byte_budget?: number } = {}) {
    return getArchive<unknown>(projectId, `/source-snapshots/${encodeURIComponent(snapshotId)}/content`, query);
  },
  adoptSourceSnapshot(projectId: string, snapshotId: string, body: ArchiveRecord) {
    return postArchive(projectId, `/source-snapshots/${encodeURIComponent(snapshotId)}/adopt`, body);
  },
  listSourceAdoptions(projectId: string, limit = 100, offset = 0) {
    return getArchive<unknown>(projectId, "/source-adoptions", { limit, offset });
  },
};
