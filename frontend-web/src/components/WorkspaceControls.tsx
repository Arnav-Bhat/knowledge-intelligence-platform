import { useState } from "react";
import { Download, Upload } from "lucide-react";
import { kipApi } from "../services/api";
import type { useWorkspace } from "../services/workspace";
import { download, ErrorMessage } from "./ui";

export type Workspace = ReturnType<typeof useWorkspace>;
export type WorkspaceFormAction = "create" | "connect" | "rename";

export const workspaceFormTitle: Record<WorkspaceFormAction, string> = {
  create: "Create workspace", connect: "Connect workspace", rename: "Rename workspace",
};

export function WorkspaceAccessForm({workspace, action, onSuccess, focus}: {
  workspace: Workspace; action: WorkspaceFormAction; onSuccess?: () => void; focus?: boolean;
}) {
  const [name, setName] = useState(action === "rename" ? workspace.active?.name ?? "" : "");
  const [id, setId] = useState("");
  const [token, setToken] = useState("");
  const connecting = action === "connect";

  async function submit() {
    let saved: boolean;
    if (connecting) {
      saved = await workspace.connect({workspaceId: id.trim(), workspaceToken: token.trim()});
      setToken("");
    } else {
      saved = await (action === "rename" ? workspace.rename(name.trim()) : workspace.create(name.trim()));
      if (saved && action === "create") setName("");
    }
    if (saved) onSuccess?.();
  }

  return <form className="form-row" onSubmit={(event) => {event.preventDefault(); void submit();}}>
    {connecting ? <>
      <label>Workspace ID<input data-initial-focus={focus || undefined} value={id} required minLength={8} onChange={(event) => setId(event.target.value)} /></label>
      <label>Access token<input value={token} required type="password" autoComplete="off" onChange={(event) => setToken(event.target.value)} /></label>
    </> : <label>{action === "rename" ? "New workspace name" : "Workspace name"}<input data-initial-focus={focus || undefined} required maxLength={128} placeholder="My knowledge workspace" value={name} onChange={(event) => setName(event.target.value)} /></label>}
    <button className={connecting ? "button" : "button primary"} disabled={workspace.busy || !(connecting ? id.trim() && token.trim() : name.trim())}>
      {connecting ? "Connect" : action === "rename" ? "Save workspace name" : "Create workspace"}
    </button>
  </form>;
}

export function useWorkspaceRecovery(workspace: Workspace) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function recover(file?: File) {
    if (!file || busy) return false;
    setBusy(true);
    setError("");
    try {
      if (file.size > 16384) throw new Error("Invalid recovery file size.");
      const credential: {workspace_id?: unknown; token?: unknown} | null = JSON.parse(await file.text());
      if (typeof credential?.workspace_id !== "string" || typeof credential.token !== "string") {
        throw new Error("Choose a KIP recovery JSON file with a workspace ID and token.");
      }
      return await workspace.connect({workspaceId: credential.workspace_id, workspaceToken: credential.token});
    } catch {
      setError("Choose a valid KIP recovery JSON file with a workspace ID and token (up to 16 KiB).");
      return false;
    } finally { setBusy(false); }
  }

  async function exportRecovery() {
    if (!workspace.active || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await kipApi.recovery({workspaceId: workspace.active.workspace_id, workspaceToken: ""});
      download(JSON.stringify(result, null, 2), "kip-workspace-recovery.json", "application/json");
    } catch (reason) { setError(reason instanceof Error ? reason.message : "Could not export the recovery file."); }
    finally { setBusy(false); }
  }
  return {busy, error, recover, exportRecovery};
}

export function WorkspaceControls({workspace, canCreate, canRename}: {
  workspace: Workspace; canCreate: boolean; canRename?: boolean;
}) {
  const recovery = useWorkspaceRecovery(workspace);
  const busy = workspace.busy || recovery.busy;
  return <div className="stack">
    <ErrorMessage>{workspace.error || recovery.error}</ErrorMessage>
    {workspace.error && <button className="button" onClick={() => void workspace.restore()} disabled={busy}>Retry saved session</button>}
    {workspace.available.length > 0 && <label>Authorized workspaces
      <select disabled={busy} value={workspace.active?.workspace_id ?? ""} onChange={(event) => {
        const selected = workspace.available.find((item) => item.workspace_id === event.target.value);
        if (selected) void workspace.select(selected);
      }}>
        <option value="" disabled>Select a workspace</option>
        {workspace.available.map((item) => <option key={item.workspace_id} value={item.workspace_id}>{item.name}</option>)}
      </select></label>}
    {canCreate && <WorkspaceAccessForm workspace={workspace} action="create" />}
    <details open={!canCreate && !workspace.active}>
      <summary>Connect with an access token</summary>
      <div className="mt-3"><WorkspaceAccessForm workspace={workspace} action="connect" /></div>
    </details>
    {workspace.active && canRename && <details key={workspace.active.workspace_id}>
      <summary>Rename current workspace</summary>
      <div className="mt-3"><WorkspaceAccessForm key={workspace.active.name} workspace={workspace} action="rename" /></div>
    </details>}
    <div className="actions">
      <label className="button"><Upload size={16} /> Import recovery JSON
        <input type="file" className="sr-only" accept=".json,application/json" disabled={busy} onChange={(event) => {
          void recovery.recover(event.currentTarget.files?.[0]); event.currentTarget.value = "";
        }} />
      </label>
      {workspace.active && <>
        {!workspace.active.demo_expires_at && <button className="button" disabled={busy} onClick={() => void recovery.exportRecovery()}><Download size={16} /> Export recovery JSON</button>}
        <button className="button" disabled={busy} onClick={() => void workspace.disconnect()}>Disconnect</button>
      </>}
    </div>
  </div>;
}
