import type {
  AgentMode,
  AgentResponse,
  AnalyticsRequest,
  AnalyticsResult,
  CapabilitiesResponse,
  ChatProfile,
  Conversation,
  ConversationPage,
  DocumentItem,
  ExecutionProfile,
  FeedbackCategory,
  HistoryEntry,
  IngestionAction,
  IngestionBatch,
  RecoveryFile,
  RAGResponse,
  StorageCapacity,
  WorkspaceCredentials,
  WorkspaceInfo,
} from "../types/api";

function authHeaders(creds: WorkspaceCredentials): Record<string, string> {
  const h: Record<string, string> = {
    "X-KIP-Workspace-ID": creds.workspaceId,
  };
  if (creds.workspaceToken) {
    h["X-KIP-Workspace-Token"] = creds.workspaceToken;
  }
  return h;
}

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

export function credentialsInvalid(error: unknown): boolean {
  return error instanceof ApiError && error.code === "workspace_credentials_invalid";
}

export function endpointUnavailable(error: unknown): boolean {
  return error instanceof ApiError && [404, 405].includes(error.status);
}

async function handleJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let payload: { error?: { code?: string; message?: string }; detail?: unknown } = {};
    try {
      payload = await res.json();
    } catch {
      // Reverse proxies may return an HTML error page.
    }
    const messages: Record<number, string> = {
      401: "Reconnect to your workspace to continue.",
      403: "This workspace does not grant access to that action.",
      413: "Choose a smaller file or split it into smaller documents.",
      429: "A request limit was reached. Check workspace capacity or try again shortly.",
      503: "KIP is temporarily unavailable. Try again shortly.",
      504: "The request timed out. Try a smaller document scope or retry shortly.",
    };
    const detail = typeof payload?.detail === "string" ? payload.detail : undefined;
    if (payload?.error?.code === "demo_expired") window.dispatchEvent(new Event("kip-demo-expired"));
    throw new ApiError(res.status, payload?.error?.code ?? "request_failed",
      payload?.error?.message || detail || messages[res.status] ||
      `KIP could not complete the request (HTTP ${res.status}). Try again.`);
  }
  return (await res.json()) as T;
}

async function readConversationStream(response: Response, onPhase?: (phase: string) => void): Promise<Conversation> {
  if (!response.ok || !response.body || !response.headers.get("Content-Type")?.includes("text/event-stream")) {
    return handleJson(response);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let completed: Conversation | undefined;
  try {
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += value;
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        const lines = frame.split(/\r?\n/);
        const event = lines.find((line) => line.startsWith("event:"))?.slice(6).trim();
        const data = lines.filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trimStart()).join("\n");
        if (!event || !data) continue;
        if (event === "complete") completed = JSON.parse(data) as Conversation;
        if (event === "progress") {
          const progress = JSON.parse(data) as {phase?: string};
          if (progress.phase) onPhase?.(progress.phase);
        }
        if (event === "error") {
          const error = JSON.parse(data) as {status: number; message: string};
          throw new ApiError(error.status, "intelligence_request_failed", error.message);
        }
      }
    }
    if (completed) return completed;
    throw new ApiError(502, "response_interrupted", "The response was interrupted. You can retry from the composer.");
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}

export const kipApi = {
  async launchDemo(includeSamples: boolean): Promise<WorkspaceInfo> {
    const query = includeSamples ? "?include_samples=true" : "";
    return handleJson(await fetch(`/api/v1/workspaces/demo${query}`, {method: "POST", cache: "no-store"}));
  },

  async workspaces(signal?: AbortSignal): Promise<WorkspaceInfo[]> {
    return handleJson(await fetch("/api/v1/workspaces/session", { signal, cache: "no-store" }));
  },

  async connect(creds: WorkspaceCredentials): Promise<WorkspaceInfo> {
    return handleJson(await fetch("/api/v1/workspaces/session", { method: "POST", headers: authHeaders(creds) }));
  },

  async disconnect(creds: WorkspaceCredentials): Promise<void> {
    const res = await fetch("/api/v1/workspaces/session", { method: "DELETE", headers: authHeaders(creds) });
    if (!res.ok) await handleJson(res);
  },

  async renameWorkspace(creds: WorkspaceCredentials, name: string): Promise<WorkspaceInfo> {
    return handleJson(await fetch("/api/v1/workspaces/session", {
      method: "PATCH", headers: {...authHeaders(creds), "Content-Type": "application/json"}, body: JSON.stringify({name}),
    }));
  },

  async recovery(creds: WorkspaceCredentials): Promise<RecoveryFile> {
    return handleJson(await fetch("/api/v1/workspaces/recovery", { method: "POST", headers: authHeaders(creds) }));
  },

  async history<T>(creds: WorkspaceCredentials, kind: "chat" | "agent", signal?: AbortSignal): Promise<HistoryEntry<T>[]> {
    return handleJson(await fetch(`/api/v1/workspaces/history/${kind}`, { headers: authHeaders(creds), signal, cache: "no-store" }));
  },

  async saveHistory(creds: WorkspaceCredentials, kind: "chat" | "agent", entryId: string, payload: unknown, signal?: AbortSignal) {
    const response = await fetch(`/api/v1/workspaces/history/${kind}/${encodeURIComponent(entryId)}`, {
      method: "PUT", headers: { ...authHeaders(creds), "Content-Type": "application/json" },
      body: JSON.stringify(payload), signal,
    });
    if (!response.ok) await handleJson(response);
  },

  async conversations(creds: WorkspaceCredentials, signal?: AbortSignal, offset = 0): Promise<Conversation[]> {
    const result = await handleJson<{conversations: Conversation[]}>(await fetch(`/api/v1/conversations?offset=${offset}`, {headers: authHeaders(creds), signal, cache: "no-store"}));
    return result.conversations;
  },

  async conversationSummaries(creds: WorkspaceCredentials, search: string, offset: number, limit: number, signal?: AbortSignal): Promise<ConversationPage> {
    const params = new URLSearchParams({offset: String(offset), limit: String(limit)});
    const headers = authHeaders(creds);
    const request: RequestInit = search
      ? {method: "POST", headers: {...headers, "Content-Type": "application/json"}, body: JSON.stringify({search})}
      : {headers};
    return handleJson(await fetch(`/api/v1/conversations/summaries?${params}`, {...request, signal, cache: "no-store"}));
  },

  async conversation(creds: WorkspaceCredentials, id: string, signal?: AbortSignal): Promise<Conversation> {
    return handleJson(await fetch(`/api/v1/conversations/${encodeURIComponent(id)}`, {headers: authHeaders(creds), signal, cache: "no-store"}));
  },

  async createConversation(creds: WorkspaceCredentials, title: string, signal?: AbortSignal): Promise<Conversation> {
    return handleJson(await fetch("/api/v1/conversations", {
      method: "POST", headers: {...authHeaders(creds), "Content-Type": "application/json"},
      body: JSON.stringify({title}), signal,
    }));
  },

  async renameConversation(creds: WorkspaceCredentials, id: string, title: string): Promise<Conversation> {
    return handleJson(await fetch(`/api/v1/conversations/${encodeURIComponent(id)}`, {
      method: "PATCH", headers: {...authHeaders(creds), "Content-Type": "application/json"}, body: JSON.stringify({title}),
    }));
  },

  async deleteConversation(creds: WorkspaceCredentials, id: string): Promise<void> {
    const response = await fetch(`/api/v1/conversations/${encodeURIComponent(id)}`, {method: "DELETE", headers: authHeaders(creds)});
    if (!response.ok) await handleJson(response);
  },

  async askConversation(
    creds: WorkspaceCredentials, id: string,
    request: {message: string; document_ids?: string[]; profile: ChatProfile; replace_turn_id?: string}, signal?: AbortSignal,
    onPhase?: (phase: string) => void,
  ): Promise<Conversation> {
    const response = await fetch(`/api/v1/conversations/${encodeURIComponent(id)}/turns`, {
      method: "POST", headers: {...authHeaders(creds), "Content-Type": "application/json", Accept: "text/event-stream"},
      body: JSON.stringify(request), signal,
    });
    return readConversationStream(response, onPhase);
  },

  async submitFeedback(creds: WorkspaceCredentials, id: string, turnId: string, category: FeedbackCategory, comment?: string): Promise<Conversation> {
    return handleJson(await fetch(`/api/v1/conversations/${encodeURIComponent(id)}/turns/${encodeURIComponent(turnId)}/feedback`, {
      method: "POST", headers: {...authHeaders(creds), "Content-Type": "application/json"}, body: JSON.stringify({category, comment}),
    }));
  },
  async health(signal?: AbortSignal): Promise<{ status: string }> {
    const timeout = AbortSignal.timeout(5000);
    const res = await fetch("/health", {signal: signal ? AbortSignal.any([signal, timeout]) : timeout, cache: "no-store"});
    return handleJson(res);
  },

  async capabilities(): Promise<CapabilitiesResponse> {
    const res = await fetch("/api/v1/capabilities");
    return handleJson(res);
  },

  async createLocalWorkspace(name: string): Promise<{
    workspace_id: string;
    name: string;
    token: string;
  }> {
    const res = await fetch("/api/v1/workspaces/local", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    return handleJson(res);
  },

  async listDocuments(creds: WorkspaceCredentials, signal?: AbortSignal,
    page?: {limit: number; offset: number; search?: string; fileType?: string},
  ): Promise<DocumentItem[]> {
    const params = new URLSearchParams();
    if (page) {
      params.set("limit", String(page.limit));
      params.set("offset", String(page.offset));
      if (page.search) params.set("search", page.search);
      if (page.fileType) params.set("file_type", page.fileType);
    }
    const query = params.size ? `?${params}` : "";
    const res = await fetch(`/api/v1/documents${query}`, {
      headers: authHeaders(creds),
      signal,
    });
    const data = await handleJson<{ documents?: DocumentItem[] } | DocumentItem[]>(res);
    return Array.isArray(data) ? data : data.documents ?? [];
  },

  async listDocumentInventory(creds: WorkspaceCredentials, signal?: AbortSignal,
    filters?: {search?: string; fileType?: string},
  ): Promise<DocumentItem[]> {
    const limit = 200;
    const documents = new Map<string, DocumentItem>();
    for (let offset = 0; ; offset += limit) {
      const page = await kipApi.listDocuments(creds, signal, {...filters, limit, offset});
      const previousSize = documents.size;
      for (const document of page) documents.set(document.document_id, document);
      if (page.length < limit || documents.size === previousSize) return [...documents.values()];
    }
  },

  async uploadDocument(
    creds: WorkspaceCredentials,
    file: File,
    documentId?: string,
    signal?: AbortSignal,
  ): Promise<Record<string, unknown>> {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch(documentId ? `/api/v1/documents/${encodeURIComponent(documentId)}/replace` : "/api/v1/documents", {
      method: "POST",
      headers: authHeaders(creds),
      body: form,
      signal,
    });
    return handleJson(res);
  },

  async ingestionBatches(creds: WorkspaceCredentials, signal?: AbortSignal): Promise<IngestionBatch[]> {
    const data = await handleJson<IngestionBatch[] | {batches: IngestionBatch[]}>(await fetch("/api/v1/ingestion/batches", {headers: authHeaders(creds), signal, cache: "no-store"}));
    return Array.isArray(data) ? data : data.batches;
  },

  async submitIngestion(creds: WorkspaceCredentials, files: File[], ocr?: boolean): Promise<IngestionBatch> {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    if (ocr) form.append("ocr", "true");
    return handleJson(await fetch("/api/v1/ingestion/batches", {method: "POST", headers: authHeaders(creds), body: form}));
  },

  async supplyIngestionPassword(creds: WorkspaceCredentials, batchId: string, fileId: string, password: string): Promise<IngestionBatch> {
    return handleJson(await fetch(`/api/v1/ingestion/batches/${encodeURIComponent(batchId)}/files/${encodeURIComponent(fileId)}/password`, {
      method: "POST", headers: {...authHeaders(creds), "Content-Type": "application/json"}, body: JSON.stringify({password}),
    }));
  },

  async controlIngestion(creds: WorkspaceCredentials, id: string, action: IngestionAction, fileIds?: string[]): Promise<IngestionBatch> {
    return handleJson(await fetch(`/api/v1/ingestion/batches/${encodeURIComponent(id)}/${action}`, {
      method: "POST", headers: {...authHeaders(creds), "Content-Type": "application/json"},
      body: JSON.stringify({file_ids: fileIds}),
    }));
  },

  async storageCapacity(creds: WorkspaceCredentials, signal?: AbortSignal): Promise<StorageCapacity> {
    return handleJson(await fetch("/api/v1/storage/capacity", {headers: authHeaders(creds), signal, cache: "no-store"}));
  },

  async analyticsDatasets(creds: WorkspaceCredentials, signal?: AbortSignal): Promise<DocumentItem[]> {
    const data = await handleJson<DocumentItem[] | {datasets: DocumentItem[]}>(await fetch("/api/v1/analytics/datasets", {headers: authHeaders(creds), signal, cache: "no-store"}));
    return Array.isArray(data) ? data : data.datasets;
  },

  async reindex(creds: WorkspaceCredentials, id: string) {
    return handleJson(await fetch(`/api/v1/documents/${encodeURIComponent(id)}/reindex`, { method: "POST", headers: authHeaders(creds) }));
  },

  async preview(creds: WorkspaceCredentials, id: string, signal?: AbortSignal): Promise<{ filename: string; text: string; truncated: boolean }> {
    return handleJson(await fetch(`/api/v1/documents/${encodeURIComponent(id)}/preview`, { headers: authHeaders(creds), signal }));
  },

  async deleteDocument(creds: WorkspaceCredentials, docId: string): Promise<void> {
    const res = await fetch(`/api/v1/documents/${encodeURIComponent(docId)}`, {
      method: "DELETE",
      headers: authHeaders(creds),
    });
    await handleJson(res);
  },

  async askRag(
    creds: WorkspaceCredentials,
    query: string,
    documentIds?: string[],
    signal?: AbortSignal,
  ): Promise<RAGResponse> {
    const res = await fetch("/api/v1/rag/answer", {
      method: "POST",
      headers: {
        ...authHeaders(creds),
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ query, document_ids: documentIds }),
      signal,
    });
    return handleJson(res);
  },

  async runAgent(
    creds: WorkspaceCredentials,
    payload: {
      task: string;
      mode: AgentMode;
      profile: ExecutionProfile;
      document_ids?: string[];
      summary_style?: "individual" | "combined";
      analytics_only?: boolean;
    },
    signal?: AbortSignal,
  ): Promise<AgentResponse> {
    const res = await fetch("/api/v1/agents/run", {
      method: "POST",
      headers: {
        ...authHeaders(creds),
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      signal,
    });
    return handleJson(res);
  },

  async runAnalytics(
    creds: WorkspaceCredentials,
    payload: AnalyticsRequest,
    signal?: AbortSignal,
  ): Promise<AnalyticsResult> {
    const res = await fetch("/api/v1/analytics/run", {
      method: "POST",
      headers: {
        ...authHeaders(creds),
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      signal,
    });
    return handleJson(res);
  },
};
