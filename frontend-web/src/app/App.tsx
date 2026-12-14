import { lazy, Suspense, useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BarChart3, BookOpen, Bot, ChevronLeft, ChevronRight, CircuitBoard, Cpu, House, LayoutDashboard, MessageSquare, Moon, Settings, Sun } from "lucide-react";
import { ErrorMessage, PageTitle } from "../components/ui";
import { apiStatusLabel, SystemStatus, type BackendState } from "../components/SystemStatus";
import { WorkspaceControls } from "../components/WorkspaceControls";
import { WorkspaceMenu } from "../components/WorkspaceMenu";
import { Overview } from "../features/Overview";
import { ApiError, kipApi } from "../services/api";
import { useWorkspace } from "../services/workspace";
import type { CapabilitiesResponse, WorkspaceCredentials } from "../types/api";
import { type Section, useNavigation } from "./navigation";
import { CapacitySettings } from "../features/CapacitySettings";
import { useUploadQueue, type UploadQueue } from "../services/ingestion";

const AgentStudio = lazy(async () => ({default: (await import("../features/AgentStudio")).AgentStudio}));
const DataIntelligence = lazy(async () => ({default: (await import("../features/DataIntelligence")).DataIntelligence}));
const DocumentLibrary = lazy(async () => ({default: (await import("../features/DocumentLibrary")).DocumentLibrary}));
const KnowledgeChat = lazy(async () => ({default: (await import("../features/KnowledgeChat")).KnowledgeChat}));

const sections = [
  {id: "overview", title: "Overview", short: "Overview", icon: LayoutDashboard},
  {id: "chat", title: "Knowledge Chat", short: "Chat", icon: MessageSquare},
  {id: "agents", title: "Agent Studio", short: "Agents", icon: Bot},
  {id: "analytics", title: "Data Intelligence", short: "Data", icon: BarChart3},
  {id: "documents", title: "Document Library", short: "Library", icon: BookOpen},
  {id: "settings", title: "Settings & System", short: "Settings", icon: Settings},
] as const;
export function App() {
  const workspace = useWorkspace();
  const qc = useQueryClient();
  const {route, navigate: setRoute} = useNavigation();
  const section = route.section;
  const [dark, setDark] = useState(() => localStorage.getItem("kip_theme") !== "light");
  const [collapsed, setCollapsed] = useState(false);
  const [includeSamples, setIncludeSamples] = useState(false);
  const caps = useQuery({queryKey: ["capabilities"], queryFn: kipApi.capabilities});
  const health = useQuery({queryKey: ["health"], queryFn: ({signal}) => kipApi.health(signal), refetchInterval: 30000, retry: false});
  const canCreate = Boolean(caps.data?.local_provisioning_enabled);
  const canRename = Boolean(caps.data?.workspace_rename_enabled);
  const workspaceId = workspace.active?.workspace_id;
  const demo = Boolean(workspace.active?.demo_expires_at);
  const workspaceCaps = demo && caps.data ? {...caps.data,
    max_upload_bytes: Math.min(caps.data.max_upload_bytes, caps.data.demo_max_upload_bytes ?? caps.data.max_upload_bytes)} : caps.data;
  const queue = useUploadQueue(workspaceId, workspaceCaps);
  const detail = !route.workspace || route.workspace === workspaceId ? route.detail : undefined;

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("kip_theme", dark ? "dark" : "light");
  }, [dark]);
  useEffect(() => () => {
    if (workspaceId) qc.removeQueries({queryKey: ["workspace", workspaceId]});
  }, [qc, workspaceId]);

  function navigate(next: Section) {
    if (next !== section) setRoute(next);
  }

  function selectDetail(next?: string, replace = false) {
    setRoute(section, next, workspaceId, replace);
  }

  const demoLaunch = !workspace.active && caps.data?.public_demo_enabled && <div className="panel stack">
    {workspace.demoReset && <p role="status">Your previous workspace was cleared. Launch KIP to start a new workspace.</p>}
    <p>Start a workspace to ask questions, explore documents, and analyze your data.</p>
    <label className="check-label"><input type="checkbox" checked={includeSamples} onChange={(event) => setIncludeSamples(event.target.checked)} /> Include sample documents</label>
    <div><button type="button" className="button primary" disabled={workspace.busy} onClick={() => {
      setRoute("overview");
      void workspace.launchDemo(includeSamples);
    }}>Launch KIP</button></div>
  </div>;

  const state: BackendState = health.isFetching && health.isError ? "reconnecting" : health.isError ? "unavailable"
    : health.isPending ? "checking" : health.data.status === "healthy" ? "available" : "degraded";
  const title = sections.find((item) => item.id === section)?.title;

  return <div className={`shell ${collapsed ? "collapsed" : ""}`}>
    <a className="skip-link" href="#main-content">Skip to content</a>
    <aside className="sidebar">
      <button className="brand" onClick={() => navigate("overview")} aria-label="KIP overview"><span className="brand-mark"><CircuitBoard size={22} /></span><span className="nav-text"><strong>KIP</strong><small>Knowledge Intelligence Platform</small></span></button>
      <p className="nav-text sidebar-tagline">Retrieve. Reason. Verify. Deliver.</p>
      <nav className="desktop-nav" aria-label="Main navigation">
        {sections.map(({id, title, icon: Icon}) => <button key={id} onClick={() => navigate(id)} aria-current={section === id ? "page" : undefined} title={title}><Icon size={19} /><span className="nav-text">{title}</span></button>)}
      </nav>
      <div className="sidebar-footer">
        <div className="sidebar-current nav-text">
          <span className="muted">Current workspace</span>
          <WorkspaceMenu workspace={workspace} placement="sidebar" canCreate={canCreate} canRename={canRename} onSettings={() => navigate("settings")} />
        </div>
        <div className="spread sidebar-meta"><span className="nav-text muted">{caps.data && `KIP v${caps.data.app_version}`}</span><button className="icon-button desktop-only" aria-label={collapsed ? "Expand navigation" : "Collapse navigation"} onClick={() => setCollapsed(!collapsed)}><ChevronLeft size={18} className={collapsed ? "rotate-180" : ""} /></button></div>
      </div>
    </aside>
    <div className="main-shell">
      <header className="topbar">
        <div className="breadcrumbs" aria-label="Current location"><House size={16} /><span>Workspace</span><ChevronRight size={14} /><strong>{title}</strong></div>
        <button className="mobile-brand" aria-label="KIP overview" onClick={() => navigate("overview")}><span className="brand-mark"><CircuitBoard size={19} /></span><strong>KIP</strong></button>
        <div className="actions topbar-actions">
          <span role="status" className={`health-pill api-state is-${state}`} title={apiStatusLabel[state]}><span className="dot" /><span>{apiStatusLabel[state]}</span></span>
          <WorkspaceMenu workspace={workspace} placement="topbar" canCreate={canCreate} canRename={canRename} onSettings={() => navigate("settings")} />
          <button className="icon-button" title="Switch appearance" aria-label={dark ? "Switch to light theme" : "Switch to dark theme"} onClick={() => setDark(!dark)}>{dark ? <Sun size={20} /> : <Moon size={20} />}</button>
        </div>
      </header>
      <main id="main-content" tabIndex={-1}>
        <Suspense fallback={<p className="panel item-skeleton" role="status">Loading {title}…</p>}>
        {section === "settings" ? <section className="stack page-content">
          <PageTitle title="Settings & System" description="Manage workspace access and see the currently configured services." />
          <div className="settings-grid">
            <div className="stack">
              {demoLaunch}
              <div className="panel stack"><h2 className="section-title"><BookOpen size={19} /> Workspace access</h2><WorkspaceControls workspace={workspace} canCreate={canCreate} canRename={canRename} /></div>
              {workspaceId && <CapacitySettings workspaceId={workspaceId} onViewQueue={() => navigate("documents")} batches={queue.batches} caps={caps.data} />}
            </div>
            <div className="stack">
              <div className="panel stack"><h2 className="section-title"><Cpu size={19} /> System diagnostics</h2><SystemStatus caps={caps.data} state={state} onCheck={() => void health.refetch()} /><ErrorMessage>{caps.error?.message}</ErrorMessage></div>
              {caps.data && <div className="panel stack provider-settings">
                <div><h2>Embedding provider</h2><p className="muted">{caps.data.embedding_provider} · {caps.data.embedding_model} · {caps.data.embedding_dimensions} dimensions</p></div>
                <div><h2>Generation provider</h2><p className="muted">{caps.data.llm_provider} · {caps.data.llm_model}</p></div>
              </div>}
              <div className="panel spread"><div><h2 className="section-title"><Sun size={19} /> Appearance</h2><p className="muted">{dark ? "Dark" : "Light"} theme</p></div><button className="button" onClick={() => setDark(!dark)}>Use {dark ? "light" : "dark"} theme</button></div>
            </div>
          </div>
        </section> : workspace.active ? <WorkspaceViews key={workspace.active.workspace_id} workspaceId={workspace.active.workspace_id} section={section} dark={dark} caps={workspaceCaps} navigate={navigate} state={state} detail={detail} selectDetail={selectDetail} queue={queue} /> : <section className="welcome stack page-content">
          <div className="welcome-intro"><span className="brand-mark"><CircuitBoard size={27} /></span><h1>Welcome to KIP</h1><p className="muted">Open a workspace to retrieve answers, review evidence and analyze documents.</p></div>
          {workspace.busy && <p role="status">Checking workspace access…</p>}
          {demoLaunch}
          <div className="panel stack"><h2>Workspace access</h2><WorkspaceControls workspace={workspace} canCreate={canCreate} /></div>
        </section>}
        </Suspense>
      </main>
    </div>
    <nav className="mobile-nav" aria-label="Mobile navigation">
      {sections.map(({ id, title, short, icon: Icon }) => <button type="button" key={id} aria-label={title} aria-current={section === id ? "page" : undefined} onClick={() => navigate(id)}>
        <Icon size={19} /><span>{short}</span>
      </button>)}
    </nav>
  </div>;
}

function WorkspaceViews({workspaceId, section, dark, caps, navigate, state, detail, selectDetail, queue}: {
  workspaceId: string; section: Section; dark: boolean; caps?: CapabilitiesResponse; navigate: (section: Section) => void;
  state: BackendState; detail?: string; selectDetail: (value?: string, replace?: boolean) => void; queue: UploadQueue;
}) {
  const credentials: WorkspaceCredentials = {workspaceId, workspaceToken: ""};
  const documents = useQuery({
    queryKey: ["workspace", workspaceId, "documents"], enabled: section !== "documents",
    queryFn: ({signal}) => kipApi.listDocumentInventory(credentials, signal),
  });
  const error = documents.error;
  if (section !== "documents" && error instanceof ApiError && (error.status === 401 || error.status === 403)) {
    return <div className="panel stack"><ErrorMessage>{error.message}</ErrorMessage><button className="button" onClick={() => navigate("settings")}>Workspace settings</button></div>;
  }
  const docs = documents.data ?? [];
  const ready = docs.filter((doc) => doc.semantic_ready ?? (!doc.status || ["indexed", "active", "ready"].includes(doc.status)));
  return <div className={`page-content page-${section}`}>
    {section !== "documents" && documents.isPending && <p role="status" className="muted">Loading workspace documents…</p>}
    {section !== "documents" && documents.isError && <div className="actions"><ErrorMessage>{documents.error.message}</ErrorMessage><button className="button" onClick={() => void documents.refetch()}>Retry</button></div>}
    {section === "chat" && <KnowledgeChat docs={ready} inventory={docs} inventoryReady={documents.isSuccess} credentials={credentials} conversationId={detail} selectConversation={selectDetail} />}
    {section === "agents" && <AgentStudio docs={ready} credentials={credentials} dark={dark} reportId={detail} selectReport={selectDetail} />}
    {section === "analytics" && <DataIntelligence docs={docs} credentials={credentials} dark={dark} />}
    {section === "documents" && <DocumentLibrary credentials={credentials} caps={caps} preview={detail} setPreview={selectDetail} queue={queue} />}
    {section === "overview" && <Overview docs={documents.data} credentials={credentials} caps={caps} navigate={navigate} state={state} />}
  </div>;
}

