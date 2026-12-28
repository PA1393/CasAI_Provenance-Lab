import { afterEach, expect, test } from "bun:test";
import { clearMocks, mockIPC } from "@tauri-apps/api/mocks";
import { checkConnection, DEFAULT_API_URL, fetchApi } from "../src/connection";

const globals = globalThis as typeof globalThis & { isTauri?: boolean };
const originalWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
const originalFlag = globals.isTauri;
afterEach(() => {
  clearMocks();
  if (originalWindow) Object.defineProperty(globalThis, "window", originalWindow);
  else Reflect.deleteProperty(globalThis, "window");
  globals.isTauri = originalFlag;
});

function nativeMock() {
  Object.defineProperty(globalThis, "window", { value: globalThis, configurable: true });
  globals.isTauri = true;
  const calls: { command: string; payload: unknown }[] = [];
  mockIPC((command, args) => {
    calls.push({ command, payload: args });
    const path = (args as { path: string }).path;
    const body = path === "/health" ? { status: "ok" } : path === "/openapi.json"
      ? { paths: {
        "/api/v1/intake/research-drafts": { post: {} },
        "/api/v1/intake/research-drafts/{draft_id}": { get: {} },
        "/api/v1/intake/research-drafts/{draft_id}/confirm": { post: {} },
        "/api/v1/intake/datasets/inspect-text": { post: {} },
        "/api/v1/intake/confirmed-versions/{version_id}/fasta": { get: {} },
        "/api/v1/intake/confirmed-versions/{version_id}/research-objects": { post: {} },
        "/api/v1/runs/{run_id}/export": { get: {} },
        "/api/v1/demo/capabilities": { get: {} },
        "/api/v1/runs/metrics": { get: {} },
        "/api/v1/auth/login": { post: {} },
        "/api/v1/auth/logout": { post: {} },
        "/api/v1/auth/me": { get: {} },
        "/api/v1/folders": { get: {}, post: {} },
        "/api/v1/folders/place": { post: {} },
        "/api/v1/guide-maps": { post: {} }, "/api/v1/simulation-plans": { post: {} },
      } }
      : path === "/api/v1/demo/capabilities"
        ? { schema_version: "casai.demo-capabilities.v1", access_mode: "demo", max_sequence_bases: 5_000, run_execution_modes: ["assisted", "demo_cbe", "demo_abe"] }
        : { run_id: "synthetic-test" };
    return { status: 200, body: JSON.stringify(body) };
  });
  return calls;
}

test("native requests forward only the explicit user bearer token, not arbitrary headers or cookies", async () => {
  const calls = nativeMock();
  expect(await checkConnection(DEFAULT_API_URL)).toBe("ready");
  const response = await fetchApi(`${DEFAULT_API_URL}/api/v1/runs`, {
    method: "POST", body: '{"research_object_id":"synthetic"}',
    headers: { Authorization: "Bearer user.jwt.token", "X-Secret": "must-not-be-forwarded" }, credentials: "include",
  });
  expect(await response.json()).toEqual({ run_id: "synthetic-test" });
  expect(calls.at(-1)).toEqual({ command: "api_request", payload: {
    method: "POST", path: "/api/v1/runs", body: '{"research_object_id":"synthetic"}',
    accessToken: "user.jwt.token",
  } });
});

test("native reads honor abort without waiting for the IPC request to settle", async () => {
  nativeMock();
  let release!: (value: { status: number; body: string }) => void;
  mockIPC(() => new Promise(resolve => { release = resolve; }));
  const controller = new AbortController();
  const request = fetchApi(`${DEFAULT_API_URL}/health`, { signal: controller.signal });
  controller.abort();
  const outcome = await Promise.race([
    request.then(() => "resolved", error => error.name),
    new Promise(resolve => setTimeout(() => resolve("did not abort promptly"), 100)),
  ]);
  expect(outcome).toBe("AbortError");
  release({ status: 200, body: "{}" });
});

test("native transport rejects off-origin addresses, URL credentials and pre-aborted requests", async () => {
  const calls = nativeMock();
  for (const url of ["https://evil.example/health", `${DEFAULT_API_URL}/health?key=x`, "https://user:password@casaiprovenancelab.vercel.app/health"]) {
    await expect(fetchApi(url)).rejects.toThrow("approved");
  }
  const controller = new AbortController();
  controller.abort();
  await expect(fetchApi(`${DEFAULT_API_URL}/health`, { signal: controller.signal })).rejects.toThrow();
  expect(calls).toHaveLength(0);
});
