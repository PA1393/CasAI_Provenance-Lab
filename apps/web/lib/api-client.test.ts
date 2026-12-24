import { afterEach, test } from "node:test";
import assert from "node:assert/strict";
import { createRun, getDemoCapabilities, getRunExport, searchRag } from "./api/client";
import { ApiError, submissionMayExist } from "./api/errors";

const original = globalThis.fetch;
afterEach(() => { globalThis.fetch = original; });

test("vault search inherits the backend threshold unless explicitly overridden", async () => {
  const requests: Record<string, unknown>[] = [];
  globalThis.fetch = (async (_, init) => {
    requests.push(JSON.parse(init?.body as string));
    return Response.json({ items: [] });
  }) as typeof fetch;
  await searchRag("synthetic default");
  await searchRag("synthetic zero", 2, 0);
  await searchRag("synthetic threshold", 3, 0.7);
  assert.equal(Object.hasOwn(requests[0], "match_threshold"), false);
  assert.equal(requests[1].match_threshold, 0);
  assert.equal(requests[2].match_threshold, 0.7);
});

test("run mode is explicit and both reads and writes have bounded credential-free requests", async () => {
  globalThis.fetch = (async (_, init) => {
    assert(init?.signal instanceof AbortSignal);
    assert.equal(init?.credentials, "omit");
    assert.equal(init?.redirect, "error");
    assert.equal(JSON.parse(init?.body as string).execution_mode, "demo_cbe");
    return Response.json({ run_id: "example" });
  }) as typeof fetch;
  await createRun({ research_object_id: "example", prompt: "Demo", execution_mode: "demo_cbe" });
});

test("interrupted submissions require inspection and never retry or expose server internals", async () => {
  let calls = 0;
  globalThis.fetch = (async () => { calls++; return new Response("private upstream detail", { status: 500 }); }) as typeof fetch;
  const error = await createRun({ research_object_id: "example", prompt: "Demo" }).catch(error => error);
  assert(error instanceof ApiError);
  assert.equal(submissionMayExist(error), true);
  assert(!error.message.includes("private"));
  assert.equal(calls, 1);
  globalThis.fetch = (async () => Response.json({}, { status: 422 })) as typeof fetch;
  assert.equal(submissionMayExist(await createRun({ research_object_id: "example", prompt: "Demo" }).catch(error => error)), false);
});

test("missing demo support and malformed export responses are visible errors", async () => {
  globalThis.fetch = (async () => Response.json({ schema_version: "older", run_execution_modes: [] })) as typeof fetch;
  assert.equal(await getDemoCapabilities(), false);
  globalThis.fetch = (async () => new Response("<html>not JSON</html>")) as typeof fetch;
  await assert.rejects(getRunExport("demo"), /unreadable response/);
});

test("read-only vault POST failures explain setup without implying a saved run", async () => {
  globalThis.fetch = (async () => Response.json(
    { detail: { code: "vault_setup_required", provider: "synthetic-private-marker" } },
    { status: 503 },
  )) as typeof fetch;
  const error = await searchRag("synthetic query").catch(error => error);
  assert(error instanceof ApiError);
  assert.equal(error.code, "vault_setup_required");
  assert.equal(submissionMayExist(error), false);
  assert.match(error.message, /vault tables and search function/);
  assert(!error.message.includes("synthetic-private-marker"));
  assert(!error.message.includes("earlier writes"));
});
