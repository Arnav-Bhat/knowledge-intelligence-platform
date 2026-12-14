import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, ListChecks, RefreshCw, Trash2, Upload } from "lucide-react";
import { DocumentName, DocumentStatus, documentType, Empty, ErrorMessage, formatBytes, indexedDate, Modal, PageTitle, PassageContent, useRequestSignal } from "../components/ui";
import { ApiError, kipApi } from "../services/api";
import { batchInProgress, type UploadQueue } from "../services/ingestion";
import type { CapabilitiesResponse, DocumentItem, IngestionFile, WorkspaceCredentials } from "../types/api";

const pageSize = 25;
type DeleteTarget = Pick<DocumentItem, "document_id" | "filename">;

export function DocumentLibrary({credentials, demo, caps, preview, setPreview, queue}: {
  demo: boolean;
  credentials: WorkspaceCredentials; caps?: CapabilitiesResponse;
  preview?: string; setPreview: (value?: string, replace?: boolean) => void; queue: UploadQueue;
}) {
  const [operation, setOperation] = useState<"reindex" | "delete" | "select">();
  const [search, setSearch] = useState("");
  const [submittedSearch, setSubmittedSearch] = useState("");
  const [format, setFormat] = useState("");
  const [page, setPage] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [ocr, setOcr] = useState(false);
  const [previewName, setPreviewName] = useState("");
  const [selected, setSelected] = useState<Map<string, DeleteTarget>>(new Map());
  const [deleting, setDeleting] = useState<DeleteTarget[]>();
  const [failures, setFailures] = useState<{target: DeleteTarget; message: string}[]>([]);
  const [deleteProgress, setDeleteProgress] = useState(0);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const locked = useRef(false);
  const uploadInput = useRef<HTMLInputElement>(null);
  const selectAllSignal = useRequestSignal();
  const qc = useQueryClient();
  const accepted = caps?.supported_formats ?? [];
  const documentKey = ["workspace", credentials.workspaceId, "documents"];
  const request = useQuery({
    queryKey: [...documentKey, "page", page, submittedSearch, format],
    queryFn: ({signal}) => kipApi.listDocuments(credentials, signal, {limit: pageSize + 1, offset: pageSize * page, search: submittedSearch, fileType: format}),
  });
  const previewRequest = useQuery({queryKey: ["workspace", credentials.workspaceId, "document-preview", preview], enabled: Boolean(preview),
    queryFn: ({signal}) => kipApi.preview(credentials, preview!, signal)});
  const signedOut = request.error instanceof ApiError && [401, 403].includes(request.error.status);
  const docs = signedOut ? [] : request.data ?? [];
  const shown = docs.slice(0, pageSize);
  const allOnPageSelected = shown.length > 0 && shown.every((doc) => selected.has(doc.document_id));
  const busy = Boolean(operation) || queue.submitting;
  const enqueue = queue.enqueue;

  useEffect(() => {
    const debounce = window.setTimeout(() => {setSubmittedSearch(search.trim()); setPage(0);}, 250);
    return () => window.clearTimeout(debounce);
  }, [search]);
  useEffect(() => {
    if (page > 0 && request.isSuccess && !request.data.length) setPage(page - 1);
  }, [page, request.isSuccess, request.data]);

  function invalidateDocuments(ids: string[]) {
    for (const id of ids) {
      void qc.invalidateQueries({queryKey: ["workspace", credentials.workspaceId, "document-preview", id]});
      void qc.invalidateQueries({queryKey: ["workspace", credentials.workspaceId, "dataset", id]});
    }
    const related = ["documents", "storage-capacity", "analytics-datasets", "ingestion", "conversation"];
    return Promise.all(related.map((key) => qc.invalidateQueries({queryKey: ["workspace", credentials.workspaceId, key]})));
  }

  function lock(next: NonNullable<typeof operation>) {
    if (locked.current || queue.submitting) return false;
    locked.current = true;
    setOperation(next);
    setError("");
    setNotice("");
    return true;
  }

  function unlock() {
    locked.current = false;
    setOperation(undefined);
  }

  function selectDocuments(items: DeleteTarget[], include: boolean) {
    setSelected((previous) => {
      const next = new Map(previous);
      for (const item of items) {
        if (include) next.set(item.document_id, item);
        else next.delete(item.document_id);
      }
      return next;
    });
  }

  async function selectMatching() {
    if (!lock("select")) return;
    try {
      selectDocuments(await kipApi.listDocumentInventory(credentials, selectAllSignal(), {search: submittedSearch, fileType: format}), true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The matching documents could not be selected.");
    } finally {unlock();}
  }

  async function reindex(doc: DocumentItem) {
    if (!lock("reindex")) return;
    try {
      await kipApi.reindex(credentials, doc.document_id);
      await invalidateDocuments([doc.document_id]);
      setNotice(`Reindexed ${doc.filename}.`);
    }
    catch (reason) {setError(reason instanceof Error ? reason.message : "Document action failed.");}
    finally {unlock();}
  }

  function confirmDelete(targets: DeleteTarget[]) {
    setFailures([]);
    setNotice("");
    setDeleting(targets);
  }

  async function deleteDocuments() {
    if (!deleting?.length || !lock("delete")) return;
    const removed: string[] = [];
    const failed: typeof failures = [];
    setDeleteProgress(0);
    try {
      // Keep at most one destructive request in flight for this selection.
      for (const target of deleting) {
        try {
          await kipApi.deleteDocument(credentials, target.document_id);
          removed.push(target.document_id);
        } catch (reason) {
          failed.push({target, message: reason instanceof Error ? reason.message : "Deletion failed. Try again."});
        }
        setDeleteProgress(removed.length + failed.length);
      }
      setSelected((previous) => {
        const next = new Map(previous);
        for (const id of removed) next.delete(id);
        for (const {target} of failed) next.set(target.document_id, target);
        return next;
      });
      if (removed.length) {
        await invalidateDocuments(removed);
        setNotice(`Deleted ${removed.length} ${removed.length === 1 ? "document" : "documents"}.`);
      }
      setFailures(failed);
      setDeleting(failed.length ? failed.map(({target}) => target) : undefined);
    } finally {unlock();}
  }

  return <section className="stack">
    <PageTitle title="Document Library" description="Upload, inspect and maintain the source files in this workspace.">
      <button className="button primary" disabled={busy} onClick={() => uploadInput.current?.click()}><Upload size={17} /> Upload files</button>
    </PageTitle>
    <div className={`panel dropzone ${dragging ? "is-dragging" : ""}`} onDragOver={(event) => {event.preventDefault(); setDragging(!busy);}} onDragLeave={(event) => {if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);}} onDrop={(event) => {event.preventDefault(); setDragging(false); if (!busy) void enqueue(Array.from(event.dataTransfer.files), undefined, undefined, ocr);}}>
      <Upload size={25} /><h2>Drop files here to index them</h2>
      <p className="muted">{accepted.map((type) => type.toUpperCase()).join(", ")}{caps ? ` · Up to ${formatBytes(caps.max_upload_bytes)} per file` : ""}</p>
      <label className="button">Choose files<input ref={uploadInput} className="sr-only" type="file" multiple disabled={busy} accept={accepted.map((type) => `.${type}`).join(",")} onChange={(event) => {void enqueue(Array.from(event.target.files ?? []), undefined, undefined, ocr); event.target.value = "";}} /></label>
      {!demo && <label className="check-label"><input type="checkbox" checked={ocr} onChange={(event) => setOcr(event.target.checked)} /> Request text recognition for scanned PDFs</label>}
    </div>
    <ErrorMessage>{error}</ErrorMessage>
    {operation === "reindex" && <p role="status" className="notice">Reindexing document…</p>}
    {!deleting && notice && <p role="status" className="notice success toast">{notice}</p>}
    {!signedOut && <ProcessingQueue queue={queue} />}
    <div className="panel stack"><div className="form-row library-toolbar"><label>Search documents<input placeholder="Search by filename" value={search} maxLength={128} onChange={(event) => setSearch(event.target.value)} /></label>
      <label>File type<select value={format} onChange={(event) => {setFormat(event.target.value); setPage(0);}}><option value="">All files</option>{accepted.map((type) => <option key={type} value={type}>{type.toUpperCase()}</option>)}</select></label>
      </div>
      {!signedOut && (shown.length > 0 || selected.size > 0) && <div className="actions library-selection" aria-label="Document selection">
        <span role="status" className="muted">{selected.size.toLocaleString()} selected</span>
        <button className="button compact" disabled={busy || !shown.length} onClick={() => selectDocuments(shown, !allOnPageSelected)}>{allOnPageSelected ? "Deselect current page" : "Select current page"}</button>
        <button className="button compact" disabled={busy || !shown.length || search.trim() !== submittedSearch} onClick={() => void selectMatching()}>{operation === "select" ? "Selecting documents…" : "Select all matching documents"}</button>
        <button className="button compact" disabled={busy || !selected.size} onClick={() => setSelected(new Map())}>Clear selection</button>
        <button className="button compact danger" disabled={busy || !selected.size} onClick={() => confirmDelete([...selected.values()])}><Trash2 size={16} /> Delete selected ({selected.size})</button>
      </div>}
      {request.isPending && <p className="panel item-skeleton" role="status">Loading document inventory…</p>}
      {request.isError && <div className="actions"><ErrorMessage>{request.error.message}</ErrorMessage><button className="button" onClick={() => void request.refetch()}>Retry inventory</button></div>}
      {request.isSuccess && !shown.length && <Empty title={submittedSearch || format ? "No matching documents" : "Your library is empty"}>{submittedSearch || format ? "Change the search or file type." : "Upload a file to start building your knowledge base."}</Empty>}
      {shown.length > 0 && <div className="table-wrap"><table className="document-table"><thead><tr><th scope="col">File</th><th scope="col" className="library-extra">Type</th><th scope="col">Size</th><th scope="col">Status</th><th scope="col">Chunks</th><th scope="col" className="library-extra">Indexed</th><th scope="col">Actions</th></tr></thead><tbody>{shown.map((doc) => {
        const date = indexedDate(doc);
        const checked = selected.has(doc.document_id);
        return <tr key={doc.document_id} className={checked ? "is-selected" : undefined}><td><div className="document-select"><input type="checkbox" aria-label={`Select ${doc.filename}`} checked={checked} disabled={busy} onChange={(event) => selectDocuments([doc], event.target.checked)} /><DocumentName filename={doc.filename} /></div></td><td className="library-extra">{documentType(doc.filename)}</td><td>{formatBytes(doc.size_bytes)}</td><td><DocumentStatus status={doc.status} /></td><td>{doc.chunks_indexed ?? doc.chunk_count ?? 0}<span className="mobile-only">&nbsp;chunks</span></td><td className="library-extra">{date ? date.toLocaleDateString() : "—"}</td><td><div className="actions nowrap">
          <button className="icon-button" aria-label={`Preview ${doc.filename}`} title="Preview" onClick={() => {setPreviewName(doc.filename); setPreview(doc.document_id);}}><Eye size={17} /></button>
          {!demo && <><label className="icon-button" title="Replace"><Upload size={17} /><input type="file" className="sr-only" aria-label={`Replace ${doc.filename}`} accept={accepted.map((type) => `.${type}`).join(",")} disabled={busy} onChange={(event) => {void enqueue(Array.from(event.target.files ?? []), doc.document_id); event.target.value = "";}} /></label>
          <button className="icon-button" disabled={busy} aria-label={`Reindex ${doc.filename}`} title="Reindex" onClick={() => void reindex(doc)}><RefreshCw size={17} /></button></>}
          <button className="icon-button danger" disabled={busy} aria-label={`Delete ${doc.filename}`} title="Delete" onClick={() => confirmDelete([doc])}><Trash2 size={17} /></button>
        </div></td></tr>;
      })}</tbody></table></div>}
      {(page > 0 || docs.length > pageSize) && <nav className="actions pagination" aria-label="Page through documents">
        <button className="button" disabled={page === 0 || request.isPending} onClick={() => setPage(page - 1)}>Previous</button>
        <span className="muted">Page {page + 1}</span>
        <button className="button" disabled={docs.length <= pageSize || request.isPending} onClick={() => setPage(page + 1)}>Next</button>
      </nav>}
    </div>
    {deleting && <Modal title={`Delete ${deleting.length === 1 ? deleting[0].filename : `${deleting.length} documents`}?`} onClose={() => setDeleting(undefined)} pending={operation === "delete"} className="delete-dialog">
      <p className="muted">This permanently removes the stored source and all retained versions {deleting.length === 1 ? "of this document" : `of these ${deleting.length} documents`} from the workspace.</p>
      {operation === "delete" && <p role="status">Deleting · {deleteProgress} of {deleting.length} processed</p>}
      {failures.length > 0 && operation !== "delete" && <div role="alert" className="notice error delete-errors">
        <p>{notice && `${notice} `}{failures.length} {failures.length === 1 ? "document could" : "documents could"} not be deleted. Review the errors and retry.</p>
        <ul>{failures.map(({target, message}) => <li key={target.document_id}><strong>{target.filename}</strong> · {message}</li>)}</ul>
      </div>}
      <div className="actions">
        <button className="button" data-initial-focus disabled={operation === "delete"} onClick={() => setDeleting(undefined)}>Cancel</button>
        <button className="button danger" disabled={operation === "delete"} onClick={() => void deleteDocuments()}>{failures.length ? "Retry failed deletion" : deleting.length === 1 ? "Delete document" : `Delete ${deleting.length} documents`}</button>
      </div>
    </Modal>}
    {preview && !signedOut && <Modal key={preview} title={previewRequest.data?.filename ?? (previewName || "Document preview")} onClose={() => setPreview(undefined, true)}>
      {previewRequest.isPending && <p role="status">Loading preview…</p>}
      {previewRequest.isError && <ErrorMessage>{previewRequest.error.message}</ErrorMessage>}
      {previewRequest.data && !previewRequest.isError && <PassageContent source={{document_id: preview, text: previewRequest.data.text + (previewRequest.data.truncated ? "\n\nPreview truncated." : "")}} />}
      <div className="actions">
        <button className="button" onClick={() => setPreview(undefined, true)}>Close</button>
        {previewRequest.isError && <button className="button" onClick={() => void previewRequest.refetch()}>Retry preview</button>}
      </div>
    </Modal>}
  </section>;
}

function Pagination({page, setPage, count, label}: {page: number; setPage: (value: number) => void; count: number; label: string}) {
  if (count <= pageSize) return null;
  return <nav className="actions pagination" aria-label={`Page through ${label}`}>
    <button className="button" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
    <span className="muted">{page * pageSize + 1}–{Math.min((page + 1) * pageSize, count)} of {count}</span>
    <button className="button" disabled={(page + 1) * pageSize >= count} onClick={() => setPage(page + 1)}>Next</button>
  </nav>;
}

function statusLabel(state: string) {
  return state.replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
}

function retryTime(value?: string | number) {
  if (!value) return undefined;
  const date = new Date(typeof value === "number" && value < 1e12 ? value * 1000 : value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : undefined;
}

function ProcessingQueue({queue}: {queue: UploadQueue}) {
  const [batchId, setBatchId] = useState("");
  const [state, setState] = useState("");
  const [page, setPage] = useState(0);
  const [transferPage, setTransferPage] = useState(0);
  const [actionPending, setActionPending] = useState(false);
  const batch = queue.batches.find((item) => item.id === batchId) ?? queue.batches[0];
  const files = batch?.files ?? [];
  const visible = state ? files.filter((file) => file.state === state) : files;
  const currentPage = Math.min(page, Math.max(0, Math.ceil(visible.length / pageSize) - 1));
  const currentTransferPage = Math.min(transferPage, Math.max(0, Math.ceil(queue.transfers.length / pageSize) - 1));
  const errors = new Map<string, {count: number; representative: IngestionFile}>();
  for (const file of files) {
    if (!file.error_code) continue;
    const prior = errors.get(file.error_code);
    errors.set(file.error_code, {count: (prior?.count ?? 0) + 1, representative: file});
  }
  async function act(action: Parameters<UploadQueue["control"]>[1], files?: string[]) {
    if (!batch || actionPending) return;
    setActionPending(true);
    try { await queue.control(batch.id, action, files); }
    finally { setActionPending(false); }
  }
  const retryable = (file: IngestionFile) => ["failed", "failed_permanently", "retry_scheduled"].includes(file.state);
  const userPaused = files.some((file) => ["paused", "paused_user", "paused_by_user"].includes(file.state));
  const nextRetry = retryTime(batch?.next_retry_at);
  if (!batch && !queue.transfers.length && !queue.error) return null;

  return <section className="panel stack processing-queue" aria-label="Processing queue">
    <h2 className="section-title"><ListChecks size={19} /> Processing queue</h2>
    <ErrorMessage>{queue.error}</ErrorMessage>
    {queue.submitting && <p className="muted" role="status">Submitting files to the workspace…</p>}
    {queue.transfers.slice(currentTransferPage * pageSize, (currentTransferPage + 1) * pageSize).map((job) => <div className="spread" key={job.id}>
      <div><strong>{job.file.name}</strong><p className="muted">{job.state === "uploading" ? "Uploading and indexing…" : job.state}{job.message ? ` · ${job.message}` : ""}</p></div>
      {job.state === "failed" && <button className="button" disabled={queue.submitting} onClick={() => void queue.enqueue([job.file], job.target, job.id, job.ocr)}>Retry</button>}
    </div>)}
    <Pagination page={currentTransferPage} setPage={setTransferPage} count={queue.transfers.length} label="transfers" />
    {batch && <>
      <div className="form-row">
        <label>Batch<select value={batch.id} onChange={(event) => {setBatchId(event.target.value); setState(""); setPage(0);}}>
          {queue.batches.map((item, index) => <option key={item.id} value={item.id}>{item.files[0]?.filename ?? `Batch ${index + 1}`} · {item.total_files} files</option>)}
        </select></label>
        <label>Processing state<select value={state} onChange={(event) => {setState(event.target.value); setPage(0);}}><option value="">All states</option>{Object.keys(batch.counts).map((item) => <option key={item} value={item}>{statusLabel(item)}</option>)}</select></label>
      </div>
      <p className="muted">{Object.entries(batch.counts).map(([name, count]) => `${count} ${name.replaceAll("_", " ")}`).join(" · ")}{nextRetry ? ` · Next retry ${nextRetry}` : ""}</p>
      <div className="actions">
        {batchInProgress(batch) && (userPaused ? <button className="button" disabled={actionPending} onClick={() => void act("resume")}>Resume batch</button> : <button className="button" disabled={actionPending} onClick={() => void act("pause")}>Pause batch</button>)}
        {batchInProgress(batch) && <button className="button" disabled={actionPending} onClick={() => void act("cancel")}>Cancel pending files</button>}
        {files.some(retryable) && <button className="button" disabled={actionPending} onClick={() => void act("retry")}>Retry batch</button>}
      </div>
      {errors.size > 0 && <details><summary>Processing issues</summary><ul className="queue-issues">{[...errors.entries()].map(([code, {count, representative}]) => <li key={code}><strong>{count}</strong> · {representative.message || statusLabel(code)}</li>)}</ul></details>}
      <div className="queue-list">{visible.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map((file) => {
        const retry = retryTime(file.next_retry_at ?? file.next_attempt_at);
        return <details className="queue-file" key={file.id}><summary><DocumentName filename={file.filename} /><span className="status">{statusLabel(file.state)}</span>{file.analytics_ready && <span className="status is-ready">Analytics ready</span>}</summary>
          <div className="stack">
            {Boolean(file.chunks_total) && <p className="muted">{file.chunks_completed ?? 0} of {file.chunks_total} chunks processed</p>}
            {Boolean(file.pages_total) && <p className="muted">{file.pages_completed ?? 0} of {file.pages_total} pages processed</p>}
            {file.message && <p>{file.message}</p>}
            {retry && <p className="muted">Scheduled retry {retry}</p>}
            {file.state === "awaiting_authorized_password" && <PasswordForm onSubmit={(value) => queue.supplyPassword(batch.id, file.id, value)} />}
            {retryable(file) && <div className="actions"><button className="button" disabled={actionPending} onClick={() => void act("retry", [file.id])}>Retry file</button></div>}
          </div>
        </details>;
      })}</div>
      <Pagination page={currentPage} setPage={setPage} count={visible.length} label="processing jobs" />
    </>}
  </section>;
}

function PasswordForm({onSubmit}: {onSubmit: (value: string) => Promise<void>}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return <form className="form-row" onSubmit={(event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const field = form.elements.namedItem("pdf-password");
    if (!(field instanceof HTMLInputElement) || busy) return;
    const password = field.value;
    field.value = "";
    setBusy(true); setError("");
    void onSubmit(password).catch((reason) => setError(reason instanceof Error ? reason.message : "The password could not be applied.")).finally(() => setBusy(false));
  }}>
    <label>PDF opening password<input type="password" autoComplete="off" name="pdf-password" maxLength={1024} required /></label>
    <button className="button" disabled={busy}>Unlock for processing</button>
    <ErrorMessage>{error}</ErrorMessage>
  </form>;
}
