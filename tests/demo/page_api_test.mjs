// The long call of the demo page (demo/web/static/js/api.js, `ask`) with a fake `fetch`. Run by test_demo_page.py.
import assert from "node:assert/strict";
import { test } from "node:test";

const { ask } = await import(process.env.PAGE_API);
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
// a request that never answers and ends only when its signal is aborted, as `fetch` does
const never = (signal) => new Promise((_, reject) => signal?.addEventListener("abort", () => reject(signal.reason), { once: true }));
// an answer whose headers came and whose body never ends
const halfAnswer = (signal) => new Response(new ReadableStream({ start: (c) => signal.addEventListener("abort", () => c.error(signal.reason), { once: true }) }), { headers: { "content-type": "application/json" } });

function page(routes) {
  const sent = [];
  globalThis.fetch = async (url, opts = {}) => {
    const path = url.replace("api/k/ayse/v1/", "");
    sent.push(`${opts.method ?? "GET"} ${path}`);
    if (path === "api/sira") return json({ running: 1, waiting: 0 });
    return routes[path](opts.signal);
  };
  return sent;
}
const cancel = { "jobs/jb_1/cancel": () => json({ status: "running" }) };
const started = { ask: () => json({ job_id: "jb_1" }, 202) };
const late = { status: 503, message: /zamanında hazır olmadı/ };
// Without the limit these calls would wait for ever: the race makes that a failure and not a test that hangs.
const inTime = (promise) => Promise.race([promise, new Promise((_, reject) => setTimeout(() => reject(new Error("still waiting")), 2000).unref())]);

test("an ask that gets no answer ends at the limit; there is no job to cancel", async () => {
  const sent = page({ ask: never });
  await assert.rejects(inTime(ask("ayse", "q", { timeoutMs: 100 })), late);
  assert.deepEqual(sent, ["POST ask"]);
});

for (const [name, routes] of Object.entries({
  "a poll that gets no answer": { "jobs/jb_1": never },
  "a poll whose body never ends": { "jobs/jb_1": halfAnswer },
  "a result that gets no answer": { "jobs/jb_1": () => json({ status: "succeeded" }), "jobs/jb_1/result": never },
  "a job that stays in the queue": { "jobs/jb_1": () => json({ status: "queued" }) },
})) {
  test(`${name} ends at the limit, and the job is cancelled once`, async () => {
    const sent = page({ ...started, ...cancel, ...routes });
    await assert.rejects(inTime(ask("ayse", "q", { timeoutMs: 100 })), late);
    assert.equal(sent.filter((s) => s === "POST jobs/jb_1/cancel").length, 1);
    assert.equal(sent.filter((s) => s === "POST ask").length, 1);
  });
}

test("a visitor who leaves gets an AbortError, and the job is cancelled", async () => {
  const sent = page({ ...started, ...cancel, "jobs/jb_1": never });
  const visitor = new AbortController();
  setTimeout(() => visitor.abort(), 50);
  await assert.rejects(inTime(ask("ayse", "q", { signal: visitor.signal, timeoutMs: 5000 })), { name: "AbortError" });
  assert.ok(sent.includes("POST jobs/jb_1/cancel"));
});

test("a failed job is not cancelled and shows its reason", async () => {
  const sent = page({ ...started, "jobs/jb_1": () => json({ status: "failed", error: "why" }) });
  await assert.rejects(inTime(ask("ayse", "q", { timeoutMs: 5000 })), { status: 502, detail: "why" });
  assert.deepEqual(sent, ["POST ask", "GET jobs/jb_1"]);
});

test("an answer in time is returned", async () => {
  page({ ...started, "jobs/jb_1": () => json({ status: "succeeded" }), "jobs/jb_1/result": () => json({ status: "answered" }) });
  assert.deepEqual(await inTime(ask("ayse", "q", { timeoutMs: 5000 })), { status: "answered" });
});
