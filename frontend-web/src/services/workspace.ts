import { useCallback, useEffect, useRef, useState } from "react";
import { credentialsInvalid, kipApi } from "./api";
import type { WorkspaceCredentials, WorkspaceInfo } from "../types/api";

const activeKey = "kip_active_workspace";
const legacyKey = "kip_workspace_session";
const demoKey = "kip_last_demo_workspace";

export function useWorkspace() {
  const attempt = useRef(0);
  const changing = useRef(false);
  const [active, setActive] = useState<WorkspaceInfo>();
  const [available, setAvailable] = useState<WorkspaceInfo[]>([]);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [demoReset, setDemoReset] = useState(false);

  const restore = useCallback(async () => {
    const current = ++attempt.current;
    setBusy(true);
    setError("");
    try {
      let workspaces = await kipApi.workspaces();
      const legacy = localStorage.getItem(legacyKey);
      if (legacy) {
        try {
          const parsed = JSON.parse(legacy) as WorkspaceCredentials;
          const connected = await kipApi.connect(parsed);
          if (current !== attempt.current) return;
          localStorage.setItem(activeKey, connected.workspace_id);
          localStorage.removeItem(legacyKey);
          workspaces = await kipApi.workspaces();
        } catch (reason) {
          if (credentialsInvalid(reason) || reason instanceof SyntaxError) localStorage.removeItem(legacyKey);
          else throw reason;
        }
      }
      if (current !== attempt.current) return;
      setAvailable(workspaces);
      const remembered = localStorage.getItem(activeKey);
      const restored = remembered ? workspaces.find((item) => item.workspace_id === remembered)
        : workspaces.find((item) => item.demo_expires_at);
      setActive(restored);
      setDemoReset(!restored && Boolean(remembered) && remembered === localStorage.getItem(demoKey));
    } catch (reason) {
      if (current === attempt.current) setError(reason instanceof Error ? reason.message : "Could not restore your workspace. Try again.");
    } finally {
      if (current === attempt.current) setBusy(false);
    }
  }, []);

  useEffect(() => {
    void restore();
    return () => { attempt.current += 1; };
  }, [restore]);

  useEffect(() => {
    if (!active?.demo_expires_at) return;
    const recheck = () => {if (!changing.current) void restore();};
    const timer = window.setTimeout(recheck, Math.max(0, active.demo_expires_at * 1000 - Date.now()) + 250);
    window.addEventListener("kip-demo-expired", recheck);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("kip-demo-expired", recheck);
    };
  }, [active?.demo_expires_at, restore]);

  async function activate(request: () => Promise<WorkspaceInfo>) {
    if (changing.current) return false;
    changing.current = true;
    const current = ++attempt.current;
    setBusy(true);
    setError("");
    try {
      const next = await request();
      const workspaces = await kipApi.workspaces();
      if (current !== attempt.current) return false;
      setAvailable(workspaces);
      if (!workspaces.some((item) => item.workspace_id === next.workspace_id)) {
        throw new Error("Your browser did not retain the session. Check cookie settings and reconnect.");
      }
      localStorage.setItem(activeKey, next.workspace_id);
      if (next.demo_expires_at) localStorage.setItem(demoKey, next.workspace_id);
      setDemoReset(false);
      setActive(next);
      return true;
    } catch (reason) {
      if (current === attempt.current) setError(reason instanceof Error ? reason.message : "Workspace connection failed.");
      return false;
    } finally {
      changing.current = false;
      if (current === attempt.current) setBusy(false);
    }
  }

  async function disconnect() {
    if (!active || changing.current) return false;
    changing.current = true;
    const current = ++attempt.current;
    setBusy(true);
    setError("");
    try {
      await kipApi.disconnect({ workspaceId: active.workspace_id, workspaceToken: "" });
      if (current !== attempt.current) return false;
      localStorage.removeItem(activeKey);
      if (active.demo_expires_at) localStorage.removeItem(demoKey);
      setAvailable((prior) => prior.filter((item) => item.workspace_id !== active.workspace_id));
      setActive(undefined);
      return true;
    } catch (reason) {
      if (current === attempt.current) setError(reason instanceof Error ? reason.message : "Could not disconnect. Try again.");
      return false;
    } finally {
      changing.current = false;
      if (current === attempt.current) setBusy(false);
    }
  }

  const rename = (name: string) => active
    ? activate(() => kipApi.renameWorkspace({workspaceId: active.workspace_id, workspaceToken: ""}, name))
    : Promise.resolve(false);

  return {
    active, available, busy, error, demoReset, restore, disconnect, rename,
    launchDemo: () => activate(kipApi.launchDemo),
    create: (name: string) => activate(() => kipApi.createLocalWorkspace(name)),
    connect: (credentials: WorkspaceCredentials) => activate(() => kipApi.connect(credentials)),
    select: (item: WorkspaceInfo) => activate(async () => item),
  };
}
