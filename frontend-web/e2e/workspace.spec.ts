import { test, expect } from "@playwright/test";
import type { Page, Response } from "@playwright/test";
import { spawn } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { once } from "node:events";
import { join, resolve } from "node:path";

const root = resolve("..");
const base = "http://127.0.0.1:8765";
const localState = join(root, ".data");
const timings: Record<string, number> = {};
let dataDir: string;
let server: ChildProcess | undefined;

async function start() {
  const venvPython = join(root, process.platform === "win32" ? ".venv/Scripts/python.exe" : ".venv/bin/python");
  const python = process.env.KIP_TEST_PYTHON || (existsSync(venvPython) ? venvPython : "python");
  const probe = await fetch(`${base}/ready`).catch(() => undefined);
  if (probe) throw new Error("The browser fixture port is already occupied.");
  server = spawn(python, ["-m", "tests.browser_fixture"], {
    cwd: root, windowsHide: true, stdio: ["pipe", "inherit", "inherit"],
    env: {...process.env, PYTHONPATH: join(root, "backend"), WORKSPACE_AUTH_ENFORCE: "true", DEPLOYMENT_PROFILE: "local", ALLOW_LOCAL_PROVISIONING: "true", LOG_LEVEL: "WARNING",
      PUBLIC_DEMO_ENABLED: "true", PUBLIC_DEMO_ORIGIN: base, PUBLIC_DEMO_RENDER_EDGE: "false",
      WORKSPACE_DB_PATH: join(dataDir, "kip.db"), DOCUMENT_STORAGE_DIR: join(dataDir, "sources"), KIP_BROWSER_CHROMA: join(dataDir, "chroma")},
  });
  await expect.poll(async () => {
    if (server?.exitCode != null) throw new Error(`Fixture API exited with ${server.exitCode}`);
    return (await fetch(`${base}/ready`).catch(() => undefined))?.status;
  }, {timeout: 30000}).toBe(200);
}

async function stop() {
  if (server && server.exitCode === null && server.signalCode === null) {
    const exitSignal = AbortSignal.timeout(8000);
    const exited = once(server, "exit", {signal: exitSignal});
    server.stdin?.end("\n");
    await exited;
  }
  server = undefined;
}

async function navigate(page: Page, label: string) {
  const mobileNav = page.getByRole("navigation", {name: "Mobile navigation"});
  const navigation = await mobileNav.isVisible() ? mobileNav : page.getByRole("navigation", {name: "Main navigation"});
  await navigation.getByRole("button", {name: label, exact: true}).click();
}

async function waitForIndexedBatch(page: Page, admission: Response) {
  expect(admission.status()).toBe(202);
  const {id} = await admission.json();
  const workspaceId = await admission.request().headerValue("X-KIP-Workspace-ID");
  if (!workspaceId) throw new Error("The upload request did not identify its workspace.");

  await expect.poll(async () => {
    const batch = await page.request.get(`/api/v1/ingestion/batches/${id}`, {
      headers: {"X-KIP-Workspace-ID": workspaceId},
    });
    expect(batch.ok()).toBe(true);
    return (await batch.json()).state;
  }, {message: `Ingestion batch ${id} should finish indexing`, timeout: 30_000}).toBe("indexed");
}

test.beforeAll(async () => {
  if (!existsSync(join(root, "frontend-web/dist/index.html"))) throw new Error("Build the production React app before running Playwright.");
  mkdirSync(localState, {recursive: true});
  dataDir = mkdtempSync(join(localState, "browser-"));
  await start();
});

test.afterAll(async () => { await stop(); });

test("navigation survives reload and follows browser history", async ({page}) => {
  await page.goto("/");
  await navigate(page, "Settings & System");
  await expect(page.getByRole("heading", {name: "Settings & System"})).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", {name: "Settings & System"})).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("heading", {name: "Welcome to KIP"})).toBeVisible();
  await page.goForward();
  await expect(page.getByRole("heading", {name: "Settings & System"})).toBeVisible();
});

test("document selection survives paging and filtering, with recoverable partial deletion", async ({page}) => {
  await page.goto("/");
  await page.getByLabel("Workspace name").fill("Document Maintenance Lab");
  await page.getByRole("button", {name: "Create workspace"}).click();
  await expect(page.getByRole("heading", {name: "Workspace overview"})).toBeVisible();
  const sessions = await page.request.get("/api/v1/workspaces/session");
  const [{workspace_id}] = await sessions.json();
  const headers = {"X-KIP-Workspace-ID": workspace_id};
  const documents: {document_id: string; filename: string}[] = [];
  for (let index = 1; index <= 26; index += 1) {
    const filename = `maintenance-${String(index).padStart(2, "0")}.txt`;
    const response = await page.request.post("/api/v1/documents", {
      headers,
      multipart: {file: {name: filename, mimeType: "text/plain", buffer: Buffer.from(`The maintenance group validated synthetic sensor ${index}.`)}},
    });
    expect(response.ok()).toBe(true);
    const {id} = await response.json();
    expect(id).toEqual(expect.any(String));
    documents.push({document_id: id, filename});
  }
  await navigate(page, "Document Library");
  const first = documents.at(-1)!;
  const firstDelete = page.getByRole("button", {name: `Delete ${first.filename}`, exact: true});
  await firstDelete.click();
  const dialog = page.getByRole("dialog", {name: `Delete ${first.filename}?`});
  await expect(dialog).toBeInViewport();
  await expect(dialog.getByRole("button", {name: "Cancel"})).toBeFocused();
  const screenshotDir = process.env.KIP_SCREENSHOT_DIR;
  if (screenshotDir) await page.screenshot({path: join(screenshotDir, "library-delete-dialog.png"), animations: "disabled"});
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(firstDelete).toBeFocused();
  expect((await page.request.get(`/api/v1/documents/${first.document_id}/preview`, {headers})).ok()).toBe(true);

  await page.getByRole("button", {name: "Select current page"}).click();
  await expect(page.getByRole("status").filter({hasText: "25 selected"})).toBeVisible();
  await page.getByRole("button", {name: "Next", exact: true}).click();
  await expect(page.getByText("Page 2", {exact: true})).toBeVisible();
  await page.getByRole("button", {name: "Select all matching documents"}).click();
  await expect(page.getByRole("status").filter({hasText: "26 selected"})).toBeVisible();
  const filter = page.getByRole("textbox", {name: "Search documents"});
  await filter.fill(first.filename);
  await expect(page.getByRole("row").filter({hasText: documents[0].filename})).toHaveCount(0);
  await expect(page.getByRole("status").filter({hasText: "26 selected"})).toBeVisible();
  await page.getByRole("button", {name: "Clear selection"}).click();
  await expect(page.getByRole("status").filter({hasText: "0 selected"})).toBeVisible();
  await page.getByRole("button", {name: "Select all matching documents"}).click();
  await expect(page.getByRole("status").filter({hasText: "1 selected"})).toBeVisible();
  await filter.clear();
  await expect(page.getByRole("button", {name: "Next", exact: true})).toBeVisible();
  await page.getByRole("button", {name: "Next", exact: true}).click();
  const last = documents[0];
  await page.getByRole("checkbox", {name: `Select ${last.filename}`, exact: true}).check();
  await page.getByRole("button", {name: "Delete selected (2)"}).click();
  const bulkDialog = page.getByRole("dialog", {name: "Delete 2 documents?"});
  let release = () => {};
  const waitOnTest = new Promise<void>((resolve) => {release = resolve;});
  let rejectOnce = true;
  await page.route(`**/api/v1/documents/${last.document_id}`, async (route) => {
    if (route.request().method() !== "DELETE" || !rejectOnce) return route.continue();
    rejectOnce = false;
    await waitOnTest;
    await route.fulfill({status: 409, json: {detail: "The document is busy."}});
  });
  try {
    await bulkDialog.getByRole("button", {name: "Delete 2 documents"}).click();
    await expect(bulkDialog.getByRole("status")).toContainText("Deleting");
    await expect(bulkDialog.getByRole("button", {name: "Cancel"})).toBeDisabled();
    await page.keyboard.press("Escape");
    await expect(bulkDialog).toBeVisible();
  } finally {release();}
  await expect(page.getByRole("dialog", {name: `Delete ${last.filename}?`})).toContainText(last.filename);
  await expect(bulkDialog).toHaveCount(0);
  expect((await page.request.get(`/api/v1/documents/${first.document_id}/preview`, {headers})).status()).toBe(404);
  const retryDialog = page.getByRole("dialog", {name: `Delete ${last.filename}?`});
  await expect(retryDialog.getByRole("alert")).toContainText(last.filename);
  await retryDialog.getByRole("button", {name: "Retry failed deletion"}).click();
  await expect(retryDialog).toHaveCount(0);
  await expect(page.getByRole("status").filter({hasText: "Deleted 1 document."})).toBeVisible();
  await expect(page.getByText("Page 2", {exact: true})).toHaveCount(0);
  expect((await page.request.get(`/api/v1/documents/${last.document_id}/preview`, {headers})).status()).toBe(404);
});

test("workspace menus support keyboard dismissal, workspace switching and disconnect", async ({page}) => {
  await page.goto("/");
  await page.getByLabel("Workspace name").fill("Shared Menu Lab");
  await page.getByRole("button", {name: "Create workspace"}).click();
  const top = page.getByRole("button", {name: "Shared Menu Lab", exact: true});
  const sidebar = page.getByRole("button", {name: "Manage current workspace"});
  await top.focus();
  await page.keyboard.press("Enter");
  const menu = page.getByRole("menu", {name: "Workspace actions"});
  await expect(menu).toBeVisible();
  await expect(menu.getByRole("menuitem", {name: "Create workspace"})).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(menu.getByRole("menuitem", {name: "Connect workspace"})).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
  await expect(top).toBeFocused();
  await sidebar.click();
  await expect(menu).toBeInViewport();
  await page.getByRole("heading", {name: "Workspace overview"}).click();
  await expect(menu).toHaveCount(0);

  await sidebar.click();
  await menu.getByRole("menuitem", {name: "Create workspace"}).click();
  const create = page.getByRole("dialog", {name: "Create workspace"});
  await create.getByLabel("Workspace name").fill("Second Menu Lab");
  await create.getByRole("button", {name: "Create workspace"}).click();
  await expect(create).toHaveCount(0);
  await page.getByRole("button", {name: "Second Menu Lab", exact: true}).click();
  await menu.getByRole("menuitem", {name: "Shared Menu Lab", exact: true}).click();
  await expect(top).toBeVisible();
  await top.click();
  const screenshotDir = process.env.KIP_SCREENSHOT_DIR;
  if (screenshotDir) await page.screenshot({path: join(screenshotDir, "workspace-menu.png"), animations: "disabled"});
  const saved = page.waitForEvent("download");
  await menu.getByRole("menuitem", {name: "Export recovery JSON"}).click();
  const recovery = readFileSync(await (await saved).path(), "utf8");
  if (!(await menu.isVisible())) await top.click();
  await menu.getByRole("menuitem", {name: "Disconnect"}).click();
  await expect(page.getByRole("heading", {name: "Welcome to KIP"})).toBeVisible();
  await page.getByLabel("Import recovery JSON", {exact: true}).setInputFiles({name: "recovery.json", mimeType: "application/json", buffer: Buffer.from(recovery)});
  await expect(top).toBeVisible();
  await page.setViewportSize({width: 390, height: 844});
  await top.click();
  await expect(menu.getByRole("menuitem", {name: "Workspace settings"})).toBeInViewport();
  await menu.getByRole("menuitem", {name: "Workspace settings"}).click();
  await expect(page.getByRole("heading", {name: "Settings & System"})).toBeVisible();
});

test("system status reports observable API availability", async ({page}) => {
  let status = 503;
  let response = {status: "unavailable"};
  await page.route("**/health", (route) => route.fulfill({status, json: response}));
  await page.goto("/");
  await navigate(page, "Settings & System");
  await expect(page.getByRole("status").filter({hasText: "API unavailable"})).toBeVisible();
  status = 200;
  response = {status: "degraded"};
  await page.getByRole("button", {name: "Check API status"}).click();
  await expect(page.getByRole("status").filter({hasText: "API degraded"})).toBeVisible();
  response = {status: "healthy"};
  await page.getByRole("button", {name: "Check API status"}).click();
  await expect(page.getByRole("status").filter({hasText: "API available"})).toBeVisible();
  await expect(page.getByText("Configured language model")).toBeVisible();
});

test("searches saved messages beyond the first 50 conversations", async ({page}) => {
  await page.goto("/");
  await page.getByLabel("Workspace name").fill("History Search Lab");
  await page.getByRole("button", {name: "Create workspace"}).click();
  await expect(page.getByRole("heading", {name: "Workspace overview"})).toBeVisible();
  const session = await page.request.get("/api/v1/workspaces/session");
  const [workspace] = await session.json();
  const headers = {"X-KIP-Workspace-ID": workspace.workspace_id};
  const oldThread = await page.request.post("/api/v1/conversations", {headers, data: {title: "Quarterly archive"}});
  expect(oldThread.status()).toBe(201);
  const {conversation_id: threadId} = await oldThread.json();
  const oldTurn = await page.request.post(`/api/v1/conversations/${threadId}/turns`, {headers, data: {message: "Hello"}});
  expect(oldTurn.ok()).toBe(true);
  const answer: string = (await oldTurn.json()).turns[0].answer;
  for (let index = 1; index <= 51; index += 1) {
    const thread = await page.request.post("/api/v1/conversations", {headers, data: {title: `Recent discussion ${index}`}});
    expect(thread.status()).toBe(201);
  }
  const archive = await page.request.put("/api/v1/workspaces/history/chat/legacy-chat", {
    headers, data: {turns: [{question: "Legacy workspace note", result: {answer: "The preserved archive entry.", sources: []}}]},
  });
  expect(archive.status()).toBe(204);
  const legacy = await page.request.get("/api/v1/conversations", {headers});
  expect((await legacy.json()).conversations).toHaveLength(50);

  await navigate(page, "Knowledge Chat");
  await expect(page.getByRole("button", {name: "Recent discussion 51", exact: true})).toBeVisible();
  await expect(page.getByRole("button", {name: "Quarterly archive", exact: true})).toHaveCount(0);
  const search = page.getByRole("searchbox", {name: "Search conversations"});
  await search.fill("QUARTERLY");
  await expect(page.getByRole("button", {name: "Quarterly archive", exact: true})).toBeVisible();
  const answerPhrase = answer.slice(7);
  const matches = page.waitForResponse((response) => {
    const request = response.request();
    return new URL(response.url()).pathname.endsWith("/conversations/summaries") &&
      request.method() === "POST" && request.postDataJSON().search === answerPhrase;
  });
  await search.fill(answerPhrase);
  const matchResponse = await matches;
  expect(new URL(matchResponse.url()).searchParams.has("search")).toBe(false);
  expect(await matchResponse.json()).toEqual({
    conversations: [{conversation_id: threadId, title: "Quarterly archive", updated_at: expect.any(String)}],
    next_offset: null,
  });
  await page.getByRole("button", {name: "Quarterly archive", exact: true}).click();
  await expect(page.getByText(answer, {exact: true})).toBeVisible();
  await expect(page).toHaveURL(new RegExp(threadId));

  await page.getByLabel("Ask a follow-up").fill("A draft for the old conversation");
  await page.reload();
  await expect(page.getByText(answer, {exact: true})).toBeVisible();
  await expect(page.getByLabel("Ask a follow-up")).toHaveValue("A draft for the old conversation");
  const history = page.getByRole("complementary", {name: "Conversation history"});
  await expect(history.getByRole("button", {name: "Quarterly archive", exact: true})).toHaveCount(0);
  await history.getByRole("button", {name: "Next", exact: true}).click();
  await history.getByRole("button", {name: "Next", exact: true}).click();
  await expect(history.getByRole("button", {name: "Quarterly archive", exact: true})).toBeVisible();

  await search.fill("preserved archive entry");
  await history.getByRole("button", {name: "Legacy workspace note", exact: true}).click();
  await expect(page.getByText("The preserved archive entry.", {exact: true})).toBeVisible();

  await navigate(page, "Settings & System");
  await page.getByLabel("Workspace name", {exact: true}).fill("Isolated History Lab");
  await page.getByRole("button", {name: "Create workspace"}).click();
  await expect(page.getByRole("button", {name: "Isolated History Lab", exact: true})).toBeVisible();
  const sessions = await page.request.get("/api/v1/workspaces/session");
  const isolated = (await sessions.json()).find((item: {name: string}) => item.name === "Isolated History Lab");
  const isolatedHeaders = {"X-KIP-Workspace-ID": isolated.workspace_id};
  const isolatedSearch = await page.request.post("/api/v1/conversations/summaries", {headers: isolatedHeaders, data: {search: answerPhrase}});
  expect(await isolatedSearch.json()).toEqual({conversations: [], next_offset: null});
  expect((await page.request.get(`/api/v1/conversations/${threadId}`, {headers: isolatedHeaders})).status()).toBe(404);
});

test("workspace persistence, evidence and numerical analytics through the production app", async ({page, context}) => {
  page.on("pageerror", (error) => console.error(`Browser error: ${error.message}`));
  await page.goto("/");
  await expect(page.getByRole("heading", {name: "Welcome to KIP"})).toBeVisible();
  await expect(page.getByRole("button", {name: "Create workspace"})).toBeVisible();
  if (process.env.KIP_SCREENSHOT_DIR) {
    await page.screenshot({path: join(process.env.KIP_SCREENSHOT_DIR, "workspace-onboarding.png"), fullPage: true});
  }
  await page.getByLabel("Workspace name").fill("Release Acceptance Lab");
  await page.getByRole("button", {name: "Create workspace"}).click();
  await expect(page.getByRole("heading", {name: "Workspace overview"})).toBeVisible();
  expect((await context.cookies()).find((cookie) => cookie.name === "kip_browser_session")?.httpOnly).toBe(true);

  await navigate(page, "Document Library");
  const fixtures = ["Atlas", "Beacon", "Cedar", "Delta", "Elm", "Finch"].map((name, index) => ({
    name: `${name.toLowerCase()}-brief.txt`, mimeType: "text/plain",
    buffer: Buffer.from(`${name} places ${index + 2} independently verified sensors in its trial. The audit identifies ${name} as the lead team.`),
  }));
  const ingestionStart = performance.now();
  const admitted = page.waitForResponse((response) => response.url().endsWith("/api/v1/ingestion/batches") && response.request().method() === "POST");
  await page.getByLabel("Choose files").setInputFiles([...fixtures, {name: "quarterly-revenue.csv", mimeType: "text/csv", buffer: Buffer.from("Quarter,Revenue\nQ1,12\nQ2,15\nQ3,18\nQ4,21\n")}]);
  await navigate(page, "Settings & System");
  await waitForIndexedBatch(page, await admitted);
  await navigate(page, "Document Library");
  await expect(page.getByRole("region", {name: "Processing queue"})).toBeVisible();
  await expect(page.getByRole("row").filter({hasText: "quarterly-revenue.csv"})).toBeVisible();
  timings.ingestSevenFilesMs = Math.round(performance.now() - ingestionStart);
  const matchingDocuments = page.waitForResponse((response) => new URL(response.url()).searchParams.get("search") === "beacon");
  await page.getByRole("textbox", {name: "Search documents"}).fill("beacon");
  expect((await matchingDocuments).ok()).toBe(true);
  await expect(page.getByRole("row").filter({hasText: "beacon-brief.txt"})).toBeVisible();
  await expect(page.getByRole("row").filter({hasText: "atlas-brief.txt"})).toHaveCount(0);
  await page.getByRole("textbox", {name: "Search documents"}).clear();
  await page.getByRole("button", {name: "Preview atlas-brief.txt"}).click();
  await expect(page.getByRole("dialog")).toContainText("2 independently verified sensors");
  await page.reload();
  await expect(page.getByRole("dialog")).toContainText("2 independently verified sensors");
  await page.getByRole("button", {name: "Close", exact: true}).click();

  await navigate(page, "Overview");
  await expect(page.getByRole("heading", {name: "Knowledge activity"})).toBeVisible();
  await expect(page.getByRole("figure", {name: "7 current documents indexed in the last 7 days"})).toBeVisible();
  await page.getByLabel("Activity date range").selectOption("30");
  await expect(page.getByRole("figure", {name: "7 current documents indexed in the last 30 days"})).toBeVisible();
  await page.getByLabel("Activity date range").selectOption("7");

  const analyticsStart = performance.now();
  await navigate(page, "Data Intelligence");
  await expect(page.getByRole("heading", {name: "Dataset preview"})).toBeVisible();
  await page.getByRole("button", {name: "Calculate", exact: true}).click();
  await expect(page.getByRole("heading", {name: "Calculation results"})).toBeVisible();
  await expect(page.getByRole("cell", {name: "Revenue", exact: true}).locator("..")).toContainText("16.5");
  await page.getByLabel("Operation").selectOption("period_comparison");
  await page.getByRole("button", {name: "Calculate", exact: true}).click();
  await expect(page.getByText("Growth (%)")).toBeVisible();
  await expect(page.locator(".metric").filter({hasText: "Growth (%)"})).toContainText("75");
  await expect(page.locator(".metric").filter({hasText: "Highest period"})).toContainText("Q4");
  await expect(page.getByRole("row").filter({hasText: "16.67"})).toContainText("Q4");
  await expect(page.locator(".recharts-surface").first()).toBeVisible();
  const calculation = page.waitForEvent("download");
  await page.getByRole("button", {name: "Export calculation"}).click();
  await expect(await (await calculation).suggestedFilename()).toBe("kip-calculation.json");
  timings.analyticsTwoOperationsMs = Math.round(performance.now() - analyticsStart);
  if (process.env.KIP_SCREENSHOT_DIR) {
    await page.screenshot({path: join(process.env.KIP_SCREENSHOT_DIR, "analytics-growth.png"), fullPage: true});
  }

  await navigate(page, "Knowledge Chat");
  await page.locator("details.scope > summary").click();
  await page.getByLabel("atlas-brief.txt", {exact: true}).check();
  await page.getByLabel("Your question").fill("How many independently verified sensors did Atlas use?");
  const retrievalStart = performance.now();
  const streamed = page.waitForResponse((response) => response.url().endsWith("/turns") && response.request().method() === "POST");
  await page.getByRole("button", {name: "Ask KIP"}).click();
  const turn = await streamed;
  expect(turn.headers()["content-type"]).toContain("text/event-stream");
  const answerStream = await turn.text();
  expect(answerStream).toContain("event: progress");
  expect(answerStream).toContain("event: complete");
  await expect(page.getByText(/Atlas places 2 independently/)).toBeVisible();
  timings.browserRagMs = Math.round(performance.now() - retrievalStart);
  await page.getByRole("button", {name: "Source 1", exact: true}).first().click();
  await expect(page.getByRole("dialog")).toContainText("atlas-brief.txt");
  await page.getByRole("button", {name: "Close", exact: true}).click();
  await page.getByLabel("Ask a follow-up").fill("Show the supporting evidence in a table");
  await page.reload();
  await expect(page.getByLabel("Ask a follow-up")).toHaveValue("Show the supporting evidence in a table");
  await expect(page.getByText(/Atlas places 2 independently/)).toBeVisible();
  await page.getByText(/Execution and coverage/).first().click();
  await expect(page.getByText("Document scope at execution")).toBeVisible();
  await page.getByText("Outside the selected scope (6)", {exact: true}).click();
  await expect(page.getByText("beacon-brief.txt · Outside the selected scope.", {exact: true})).toBeVisible();
  await page.getByText("Give response feedback").click();
  await page.getByLabel("Response feedback", {exact: true}).selectOption("helpful");
  await page.getByRole("button", {name: "Save feedback"}).click();
  await expect(page.getByText("Response feedback saved")).toBeVisible();
  await page.getByLabel("Ask a follow-up").fill("Why did you only consider one document?");
  await page.getByRole("button", {name: "Ask KIP"}).click();
  await expect(page.getByText(/selected 1, and identified 1 as searchable/)).toBeVisible();
  if (process.env.KIP_SCREENSHOT_DIR) {
    for (const summary of await page.locator(".chat-thread details[open] > summary").all()) {
      if (await summary.isVisible()) await summary.click();
    }
    await page.locator(".chat-scroll").evaluate((region) => {region.scrollTop = 0;});
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({path: join(process.env.KIP_SCREENSHOT_DIR, "chat-with-sources.png"), fullPage: true, animations: "disabled"});
  }

  await navigate(page, "Agent Studio");
  await page.locator("details.scope > summary").click();
  for (const doc of fixtures) await page.getByLabel(doc.name, {exact: true}).check();
  await page.getByRole("textbox", {name: "Workflow task"}).fill("Summarize each of the six selected documents and include a citation map.");
  await page.getByRole("button", {name: "Run workflow"}).click();
  await expect(page.getByText("6 selected · 6 represented in synthesis · 0 uncovered")).toBeVisible();
  for (const doc of fixtures) await expect(page.getByRole("heading", {name: doc.name, exact: true})).toBeVisible();
  await expect(page.locator("svg[id^='kip-diagram-']")).toBeVisible({timeout: 20000});
  if (process.env.KIP_SCREENSHOT_DIR) {
    await page.screenshot({path: join(process.env.KIP_SCREENSHOT_DIR, "agent-six-documents.png"), fullPage: true});
  }

  for (const workflow of ["Compare documents", "Find contradictions"]) {
    await page.getByRole("button", {name: new RegExp(workflow)}).click();
    await page.getByRole("textbox", {name: "Workflow task"}).fill("Check the sensor count reported in each selected source.");
    await page.getByRole("button", {name: "Run workflow"}).click();
    await expect(page.getByText("6 selected · 6 represented in synthesis · 0 uncovered")).toBeVisible();
  }
  await page.reload();
  await expect(page.getByRole("heading", {name: /Workflow report/})).toBeVisible();

  {
    const screenshotDir = process.env.KIP_SCREENSHOT_DIR;
    if (screenshotDir) mkdirSync(screenshotDir, {recursive: true});
    for (const [viewport, width, height] of [["desktop", 1440, 1050], ["mobile", 390, 844]] as const) {
      await page.setViewportSize({width, height});
      await page.emulateMedia({reducedMotion: viewport === "mobile" ? "reduce" : "no-preference"});
      for (const theme of ["dark", "light"] as const) {
        const themeButton = page.getByRole("button", {name: `Switch to ${theme} theme`});
        if (await themeButton.isVisible()) await themeButton.click();
        for (const [name, slug] of [["Overview", "overview"], ["Knowledge Chat", "chat"], ["Agent Studio", "studio"], ["Data Intelligence", "analytics"], ["Document Library", "library"], ["Settings & System", "settings"]]) {
          await navigate(page, name);
          await expect(page.locator("main h1")).toBeVisible();
          if (slug === "chat") await expect(page.getByLabel("Ask a follow-up")).toBeVisible();
          if (slug === "library") await expect(page.getByRole("row").filter({hasText: "quarterly-revenue.csv"})).toBeVisible();
          if (slug === "analytics") await expect(page.getByRole("heading", {name: "Dataset preview"})).toBeVisible();
          await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width + 2);
          if (viewport === "mobile") await expect(page.getByRole("navigation", {name: "Mobile navigation"}).getByRole("button", {name, exact: true})).toHaveCSS("transition-duration", "0s");
          if (screenshotDir) await page.screenshot({path: join(screenshotDir, `${viewport}-${theme}-${slug}.png`), fullPage: true, animations: "disabled"});
        }
      }
    }
    await page.setViewportSize({width: 1440, height: 1050});
    if (screenshotDir) writeFileSync(join(screenshotDir, "performance.json"), JSON.stringify(timings, null, 2));
  }

  await navigate(page, "Settings & System");
  const saved = page.waitForEvent("download");
  await page.getByRole("button", {name: "Export recovery JSON"}).click();
  const downloaded = await saved;
  const recoveryPath = await downloaded.path();
  const recovery = JSON.parse(readFileSync(recoveryPath, "utf8"));
  await page.getByRole("button", {name: "Disconnect", exact: true}).click();
  await expect(page.getByRole("button", {name: "Connect workspace", exact: true})).toBeVisible();
  await page.getByLabel("Import recovery JSON").setInputFiles({name: "recovery.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(recovery))});
  await expect(page.getByRole("button", {name: "Release Acceptance Lab"})).toBeVisible();

  await stop();
  await start();
  await page.reload();
  await expect(page.getByRole("heading", {name: "Settings & System"})).toBeVisible();
  await navigate(page, "Knowledge Chat");
  await page.getByRole("button", {name: "How many independently verified sensors did Atlas use?"}).click();
  await expect(page.getByText(/Atlas places 2 independently/)).toBeVisible();
  await navigate(page, "Document Library");
  await expect(page.getByRole("row").filter({hasText: "atlas-brief.txt"})).toBeVisible();
  await page.getByLabel("Replace atlas-brief.txt").setInputFiles({name: "atlas-brief.txt", mimeType: "text/plain", buffer: Buffer.from("Atlas expanded to eight verified sensors in the second trial.")});
  await expect(page.getByText("indexed", {exact: true})).toBeVisible();
  await page.getByRole("button", {name: "Reindex atlas-brief.txt"}).click();
  await expect(page.getByRole("button", {name: "Reindex atlas-brief.txt"})).toBeEnabled();
  await page.getByRole("button", {name: "Preview atlas-brief.txt"}).click();
  await expect(page.getByRole("dialog")).toContainText("eight verified sensors");
  await page.getByRole("button", {name: "Close", exact: true}).click();
  await page.getByRole("button", {name: "Delete atlas-brief.txt"}).click();
  await page.getByRole("button", {name: "Delete document", exact: true}).click();
  await expect(page.getByRole("row").filter({hasText: "atlas-brief.txt"})).toHaveCount(0);

  await page.getByRole("button", {name: "Release Acceptance Lab"}).click();
  await page.getByRole("menuitem", {name: "Create workspace"}).click();
  const workspaceForm = page.getByRole("dialog", {name: "Create workspace"});
  await workspaceForm.getByLabel("Workspace name", {exact: true}).fill("Isolated Lab");
  await workspaceForm.getByRole("button", {name: "Create workspace", exact: true}).click();
  await expect(page.getByRole("button", {name: "Isolated Lab"})).toBeVisible();
  await navigate(page, "Knowledge Chat");
  await expect(page.getByText("Your saved conversations appear here.")).toBeVisible();
  await expect(page.getByRole("textbox", {name: "Your question"})).toHaveValue("");
  await navigate(page, "Document Library");
  await expect(page.getByText("Your library is empty")).toBeVisible();
  await page.getByLabel("Choose files").setInputFiles({name: "empty.txt", mimeType: "text/plain", buffer: Buffer.alloc(0)});
  await expect(page.getByText(/Uploaded file is empty/)).toBeVisible();
  const largeStart = performance.now();
  const large = Buffer.from(Array.from({length: 1500}, (_, i) => `Entry ${i + 1}. The acceptance archive records a reproducible sensor calibration step.\n`).join(""));
  const archiveAdmitted = page.waitForResponse((response) => response.url().endsWith("/api/v1/ingestion/batches") && response.request().method() === "POST");
  await page.getByLabel("Choose files").setInputFiles({name: "calibration-archive.txt", mimeType: "text/plain", buffer: large});
  await waitForIndexedBatch(page, await archiveAdmitted);
  await expect(page.getByRole("row").filter({hasText: "calibration-archive.txt"})).toBeVisible();
  timings.multiChunkUploadMs = Math.round(performance.now() - largeStart);
  timings.multiChunkUploadBytes = large.length;
  if (process.env.KIP_SCREENSHOT_DIR) {
    writeFileSync(join(process.env.KIP_SCREENSHOT_DIR, "performance.json"), JSON.stringify(timings, null, 2));
  }
});

test("public KIP access includes full document tools and optional samples", async ({page, context, browser}) => {
  await page.goto("/");
  const samples = page.getByRole("checkbox", {name: "Include sample documents"});
  await expect(samples).not.toBeChecked();
  await samples.check();
  const launch = page.waitForResponse((res) => new URL(res.url()).pathname === "/api/v1/workspaces/demo");
  await page.getByRole("button", {name: "Launch KIP"}).click();
  const response = await launch;
  expect(response.ok()).toBe(true);
  const guest = await response.json();
  expect(guest.token).toBeUndefined();
  const headers = {"X-KIP-Workspace-ID": guest.workspace_id};
  expect((await context.cookies()).find((cookie) => cookie.name === "kip_browser_session")?.httpOnly).toBe(true);
  await expect(page.getByRole("heading", {name: "Workspace overview"})).toBeVisible();
  await navigate(page, "Document Library");
  await expect(page.getByRole("heading", {name: "Document Library", exact: true})).toBeVisible();
  for (const name of ["harbor-pilot.txt", "hill-route-review.txt", "shuttle-ridership.csv"]) {
    await expect(page.getByRole("row").filter({hasText: name})).toBeVisible({timeout: 30_000});
  }
  const uploadInput = page.locator('main input[type="file"][multiple]');
  await expect(uploadInput).toBeEnabled();
  await expect(page.getByRole("checkbox", {name: /Request text recognition/})).toBeVisible();
  const [upload] = await Promise.all([
    page.waitForResponse((res) => res.url().endsWith("/ingestion/batches") && res.request().method() === "POST"),
    uploadInput.setInputFiles({name: "visitor-note.json", mimeType: "application/json", buffer: Buffer.from('{"note":"The fictional route stops beside the library."}')}),
  ]);
  await waitForIndexedBatch(page, upload);
  await expect(page.getByRole("row").filter({hasText: "visitor-note.json"})).toBeVisible();
  const replace = page.getByLabel("Replace visitor-note.json", {exact: true});
  const [replaced] = await Promise.all([
    page.waitForResponse((res) => res.url().endsWith("/replace") && res.request().method() === "POST"),
    replace.setInputFiles({name: "visitor-note.json", mimeType: "application/json", buffer: Buffer.from('{"note":"The fictional route now stops beside the market."}')}),
  ]);
  expect(replaced.ok()).toBe(true);
  await expect(page.getByRole("button", {name: "Reindex visitor-note.json"})).toBeEnabled();
  const [reindexed] = await Promise.all([
    page.waitForResponse((res) => res.url().endsWith("/reindex") && res.request().method() === "POST"),
    page.getByRole("button", {name: "Reindex visitor-note.json"}).click(),
  ]);
  expect(reindexed.ok()).toBe(true);
  await page.reload();
  await expect(page.getByRole("button", {name: "My workspace", exact: true})).toBeVisible();
  await expect(page.getByRole("row").filter({hasText: "visitor-note.json"})).toBeVisible();

  await navigate(page, "Data Intelligence");
  await expect(page.getByRole("heading", {name: "Dataset preview"})).toBeVisible();
  await page.getByRole("button", {name: "Calculate", exact: true}).click();
  await expect(page.getByRole("heading", {name: "Calculation results"})).toBeVisible();
  await navigate(page, "Knowledge Chat");
  await page.locator("details.scope > summary").click();
  await page.getByLabel("harbor-pilot.txt", {exact: true}).check();
  await page.getByRole("textbox", {name: "Your question"}).fill("How many passengers did the Harbor route carry in June?");
  await page.getByRole("button", {name: "Ask KIP"}).click();
  await expect(page.getByText(/160 passengers/).first()).toBeVisible();
  await navigate(page, "Agent Studio");
  await page.getByRole("button", {name: /Summarize documents/}).click();
  await page.getByRole("textbox", {name: "Workflow task"}).fill("Summarize both fictional shuttle pilot reports.");
  await page.getByRole("button", {name: "Run workflow"}).click();
  await expect(page.getByRole("heading", {name: /Workflow report/})).toBeVisible({timeout: 20_000});
  await navigate(page, "Document Library");
  await page.getByRole("button", {name: "Delete hill-route-review.txt"}).click();
  await page.getByRole("button", {name: "Delete document", exact: true}).click();
  await expect(page.getByRole("row").filter({hasText: "hill-route-review.txt"})).toHaveCount(0);

  const outside = await browser.newContext();
  try {
    expect((await outside.request.get(base + "/api/v1/documents", {headers})).status()).toBe(401);
  } finally {await outside.close();}
  await context.clearCookies();
  await page.reload();
  await expect(page.getByText("Your previous workspace was cleared. Launch KIP to start a new workspace.")).toBeVisible();
  const restart = page.waitForResponse("**/api/v1/workspaces/demo");
  await page.getByRole("button", {name: "Launch KIP"}).click();
  const restarted = await restart;
  expect(restarted.ok()).toBe(true);
  expect((await restarted.json()).workspace_id).not.toBe(guest.workspace_id);
  await expect(page.getByRole("heading", {name: "Workspace overview"})).toBeVisible();
  await navigate(page, "Document Library");
  await expect(page.getByText("Your library is empty")).toBeVisible();
});
