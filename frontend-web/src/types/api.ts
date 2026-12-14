export interface CapabilitiesResponse {
  app_name: string;
  app_version: string;
  deployment_profile: string;
  max_upload_bytes: number;
  max_workspace_bytes: number;
  local_provisioning_enabled: boolean;
  max_documents_per_workspace: number;
  max_chunks_per_workspace: number;
  supported_formats: string[];
  llm_provider: string;
  llm_model: string;
  embedding_provider: string;
  embedding_model: string;
  embedding_dimensions: number;
  embedding_quota?: Record<string, number>;
  public_demo_enabled?: boolean;
  demo_max_upload_bytes?: number | null;
  embedding_usage?: Record<string, number>;
  workspace_auth_enforced: boolean;
  workspace_rename_enabled?: boolean;
}

export interface WorkspaceCredentials {
  workspaceId: string;
  workspaceToken: string;
}

export interface WorkspaceInfo { workspace_id: string; name: string; demo_expires_at?: number | null }
export interface RecoveryFile extends WorkspaceInfo { token: string }
export interface HistoryEntry<T> { entry_id: string; updated_at: string; payload: T }

export interface DocumentItem {
  document_id: string;
  filename: string;
  chunk_count?: number;
  chunks_indexed?: number;
  size_bytes?: number;
  status?: string;
  created_at?: string | null;
  indexed_at?: string | null;
  media_type?: string;
  analytics_ready?: boolean;
  semantic_ready?: boolean;
}

export interface SourceItem {
  document_id: string | null;
  filename?: string | null;
  chunk_id?: string;
  score?: number;
  text?: string;
  content?: string;
  metadata?: Record<string, unknown>;
  rank?: number;
}

export interface RAGResponse {
  answer: string;
  sources: SourceItem[];
  retrieve_ms?: number;
  generate_ms?: number;
}

export type ChatProfile = "quick" | "intelligent" | "deep";
export type FeedbackCategory = "helpful" | "not_helpful" | "incorrect_answer" | "missing_documents" | "incorrect_citation" | "incomplete_analysis" | "calculation_concern" | "other";

export interface ExecutionRecord {
  execution_id: string;
  intent: string;
  strategy: string;
  status: string;
  available_document_ids: string[];
  selected_document_ids: string[];
  ready_document_ids: string[];
  workspace_ready_document_ids?: string[];
  candidate_document_ids?: string[];
  examined_document_ids?: string[];
  attempted_document_ids: string[];
  retrieved_document_ids: string[];
  represented_document_ids: string[];
  cited_document_ids: string[];
  reused_document_ids?: string[];
  historical_execution_id?: string | null;
  reconciled_document_count?: number;
  coverage_required?: boolean;
  document_generations?: Record<string, string>;
  uncovered_documents: {document_id: string; filename?: string; reason?: string}[];
  excluded_documents?: {document_id: string; filename?: string; reason?: string}[];
  limitations: string[];
  timings?: Record<string, number>;
  provider_status?: Record<string, string>;
}

export interface ConversationTurn {
  turn_id: string;
  question: string;
  answer: string;
  created_at: string;
  sources: SourceItem[];
  historical_source_notices?: string[];
  reconciled_document_ids?: string[] | null;
  execution?: ExecutionRecord;
  calculations?: AnalyticsResult[];
  feedback?: {category: FeedbackCategory; comment?: string} | null;
  corrective_action?: string | null;
}

export interface Conversation {
  conversation_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  turns: ConversationTurn[];
  summary?: string;
}

export type ConversationSummary = Pick<Conversation, "conversation_id" | "title" | "updated_at">;

export interface ConversationPage {
  conversations: ConversationSummary[];
  next_offset: number | null;
}

export interface IngestionFile {
  id: string;
  filename: string;
  state: string;
  error_code?: string;
  message?: string;
  chunks_total?: number;
  chunks_completed?: number;
  pages_total?: number;
  pages_completed?: number;
  analytics_ready?: boolean;
  document_id?: string;
  next_retry_at?: string | number;
  next_attempt_at?: number;
}

export interface IngestionBatch {
  id: string;
  state: string;
  files: IngestionFile[];
  counts: Record<string, number>;
  total_files: number;
  next_retry_at?: string | number;
  created_at?: number;
}

export interface StorageCapacity {
  profile: string;
  usage: Record<string, number>;
  limits: Record<string, number>;
  reserved: Record<string, number>;
  disk?: Record<string, number | boolean>;
  cleanup?: Record<string, number>;
}

export type IngestionAction = "pause" | "resume" | "cancel" | "retry";

export type AgentMode =
  | "agentic_research"
  | "multi_doc_comparison"
  | "contradiction_analysis"
  | "evidence_brief"
  | "corpus_overview"
  | "factual_qa"
  | "document_summary";

export type ExecutionProfile = "quick" | "intelligent" | "deep_research";

export interface ResponseBlock {
  type: "heading" | "paragraph" | "metric" | "table" | "chart" | "diagram" | "warning";
  level?: number;
  text?: string;
  label?: string;
  value?: string;
  unit?: string;
  title?: string;
  columns?: string[];
  rows?: Record<string, unknown>[];
  chart_type?: "bar" | "line" | "area" | "scatter";
  data?: Record<string, unknown>[];
  x_key?: string;
  y_key?: string;
  nodes?: { id: string; label: string }[];
  edges?: { source: string; target: string; label?: string }[];
  source_ref?: string;
}

export interface TraceEvent {
  step: number;
  state: string;
  event: string;
  detail: string;
  duration_ms?: number;
  result_count?: number;
}

export interface AgentResponse {
  run_id: string;
  mode: AgentMode;
  status: "complete" | "partial" | "failed";
  report: string;
  structured_sections: Record<string, string>;
  blocks: ResponseBlock[];
  evidence: {
    evidence_id: string;
    document_id: string;
    filename: string;
    chunk_id: string;
    content: string;
    score?: number;
    metadata?: Record<string, unknown>;
  }[];
  trace: TraceEvent[];
  execution_metrics: {
    duration_ms: number;
    model_calls: number;
    retrieval_calls: number;
    tool_calls: number;
    evidence_count: number;
    total_tokens?: number;
    estimated_input_tokens?: number;
    profile: string;
  };
  stopping_reason: string;
  warnings: string[];
  selected_document_ids: string[];
  examined_document_ids: string[];
  uncovered_document_ids: string[];
}

export type NumericOp = "sum" | "mean" | "median" | "min" | "max" | "count" | "distinct_count" | "std" | "var" | "percentile";
export interface AnalyticsRequest {
  document_id: string;
  operation: "inspect" | "describe" | "aggregate" | "group_by" | "correlation" | "period_comparison" | "filter" | "top_n" | "duplicates" | "quality";
  sheet_name?: string;
  column?: string;
  group_col?: string;
  value_col?: string;
  col_b?: string;
  op?: NumericOp;
  offset?: number;
  limit?: number;
  percentile?: number;
  descending?: boolean;
  filters?: { column: string; op: "eq" | "ne" | "gt" | "gte" | "lt" | "lte" | "contains"; value: string | number }[];
}

export interface AnalyticsResult {
  calculation_id: string;
  operation: string;
  document_id: string;
  sheet_name?: string;
  source_version?: number;
  source_generation?: string;
  row_count: number;
  row_scope: Record<string, unknown>;
  is_complete: boolean;
  values: Record<string, unknown>;
  table_rows: Record<string, unknown>[];
  warnings: string[];
}
