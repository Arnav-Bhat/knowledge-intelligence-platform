import { useId, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties, KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import { Check, ChevronDown, Download, LogIn, LogOut, Pencil, Plus, Settings, Upload } from "lucide-react";
import { ErrorMessage, Modal } from "./ui";
import { WorkspaceAccessForm, useWorkspaceRecovery, workspaceFormTitle } from "./WorkspaceControls";
import type { Workspace, WorkspaceFormAction } from "./WorkspaceControls";

export function WorkspaceMenu({workspace, placement, canCreate, canRename, onSettings}: {
  workspace: Workspace; placement: "topbar" | "sidebar"; canCreate: boolean; canRename: boolean; onSettings: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState<WorkspaceFormAction>();
  const [position, setPosition] = useState<CSSProperties>();
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const recoveryInput = useRef<HTMLInputElement>(null);
  const menuId = useId();
  const recovery = useWorkspaceRecovery(workspace);
  const sidebar = placement === "sidebar";
  const busy = workspace.busy || recovery.busy;
  const active = workspace.active;
  const otherWorkspaces = workspace.available.filter((item) => item.workspace_id !== active?.workspace_id);
  const status = active ? "Connected" : workspace.busy ? "Checking access…" : "Disconnected";

  useLayoutEffect(() => {
    if (!open || !trigger.current || !menu.current) return;
    const rect = trigger.current.getBoundingClientRect();
    const below = window.innerHeight - rect.bottom - 20;
    const above = rect.top - 20;
    setPosition(sidebar ? {left: rect.left, bottom: window.innerHeight - rect.top + 8, maxHeight: above}
      : {right: Math.max(12, window.innerWidth - rect.right), top: rect.bottom + 8, maxHeight: below});
    menu.current.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')?.focus();
    function dismiss(event: PointerEvent) {
      if (event.target instanceof Node && !menu.current?.contains(event.target) && !trigger.current?.contains(event.target)) setOpen(false);
    }
    const resize = () => setOpen(false);
    document.addEventListener("pointerdown", dismiss, true);
    window.addEventListener("resize", resize);
    return () => {
      document.removeEventListener("pointerdown", dismiss, true);
      window.removeEventListener("resize", resize);
    };
  }, [open, sidebar]);

  function closeMenu() {
    setOpen(false);
    trigger.current?.focus();
  }

  function openForm(action: WorkspaceFormAction) {
    closeMenu();
    setForm(action);
  }

  function handleMenuKey(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape" || event.key === "Tab") {
      if (event.key === "Escape") event.preventDefault();
      closeMenu();
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')];
    if (!items.length) return;
    event.preventDefault();
    const index = items.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "Home") items[0].focus();
    else if (event.key === "End") items.at(-1)?.focus();
    else items[(index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
  }

  return <>
    <button ref={trigger} type="button" className={sidebar ? "sidebar-workspace" : "workspace-button button"}
      aria-label={sidebar ? "Manage current workspace" : undefined} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined}
      onClick={() => setOpen(!open)} onKeyDown={(event) => {
        if (event.key === "ArrowDown") {event.preventDefault(); setOpen(true);}
      }}>
      <span className={`dot ${active ? "online" : ""}`} aria-hidden="true" />
      <span>{active?.name ?? "Connect workspace"}</span>
      <ChevronDown size={15} aria-hidden="true" />
    </button>
    <input type="file" ref={recoveryInput} hidden accept=".json,application/json" onChange={(event) => {
      const file = event.currentTarget.files?.[0];
      event.currentTarget.value = "";
      void recovery.recover(file).then((saved) => {if (saved) closeMenu();});
    }} />
    {open && createPortal(<div id={menuId} ref={menu} style={position} className="workspace-menu" role="menu" aria-label="Workspace actions" onKeyDown={handleMenuKey}>
      <div className="workspace-menu-header" role="presentation"><strong>{active?.name ?? "Workspace access"}</strong><span className="muted"><span className={`dot ${active ? "online" : ""}`} /> {status}</span></div>
      {otherWorkspaces.length > 0 && <div className="workspace-menu-group" role="group" aria-label="Switch to an authorized workspace">
        {otherWorkspaces.map((item) => <button key={item.workspace_id} type="button" role="menuitem" tabIndex={-1} title={item.name} disabled={busy}
          onClick={() => void workspace.select(item).then((saved) => {if (saved) closeMenu();})}>
          <Check size={16} aria-hidden="true" /><span>{item.name}</span>
        </button>)}
      </div>}
      <div className="workspace-menu-group" role="group" aria-label="Workspace access">
        {canCreate && <button type="button" role="menuitem" tabIndex={-1} disabled={busy} onClick={() => openForm("create")}><Plus size={16} /><span>Create workspace</span></button>}
        <button type="button" role="menuitem" tabIndex={-1} disabled={busy} onClick={() => openForm("connect")}><LogIn size={16} /><span>Connect workspace</span></button>
        {active && canRename && <button type="button" role="menuitem" tabIndex={-1} disabled={busy} onClick={() => openForm("rename")}><Pencil size={16} /><span>Rename workspace</span></button>}
        <button type="button" role="menuitem" tabIndex={-1} disabled={busy} onClick={() => recoveryInput.current?.click()}><Upload size={16} /><span>Import recovery JSON</span></button>
        {active && !active.demo_expires_at && <button type="button" role="menuitem" tabIndex={-1} disabled={busy} onClick={() => void recovery.exportRecovery()}><Download size={16} /><span>Export recovery JSON</span></button>}
      </div>
      <div className="workspace-menu-group" role="group" aria-label="Manage session">
        <button type="button" role="menuitem" tabIndex={-1} onClick={() => {closeMenu(); onSettings();}}><Settings size={16} /><span>Workspace settings</span></button>
        {active && <button type="button" role="menuitem" tabIndex={-1} disabled={busy} onClick={() => void workspace.disconnect().then((saved) => {if (saved) closeMenu();})}><LogOut size={16} /><span>Disconnect</span></button>}
      </div>
      <ErrorMessage>{recovery.error || workspace.error}</ErrorMessage>
    </div>, document.body)}
    {form && <Modal title={workspaceFormTitle[form]} onClose={() => setForm(undefined)} pending={workspace.busy}>
      <ErrorMessage>{workspace.error}</ErrorMessage>
      <WorkspaceAccessForm action={form} workspace={workspace} onSuccess={() => setForm(undefined)} focus />
      <div className="actions"><button type="button" className="button" disabled={workspace.busy} onClick={() => setForm(undefined)}>Cancel</button></div>
    </Modal>}
  </>;
}
