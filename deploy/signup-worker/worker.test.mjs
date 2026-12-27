// Tests for the sign-up Worker with a fake KV and fake network: node --test deploy/signup-worker/
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import worker from "./worker.js";

class FakeKV {
  constructor() { this.data = new Map(); }
  async get(k) { return this.data.has(k) ? this.data.get(k).value : null; }
  async getWithMetadata(k) { const v = this.data.get(k); return v ? { value: v.value, metadata: v.metadata ?? null } : { value: null, metadata: null }; }
  async put(k, value, opts = {}) { this.data.set(k, { value, metadata: opts.metadata, ttl: opts.expirationTtl }); }
  async delete(k) { this.data.delete(k); }
}

let env, calls, turnstilePasses;
beforeEach(() => {
  env = { SUBS: new FakeKV(), TURNSTILE_SITEKEY: "site-key", TURNSTILE_SECRET: "ts-secret", GITHUB_TOKEN: "gh", GITHUB_REPO: "me/runner", WORKFLOW: "dailypicks.yml" };
  calls = []; turnstilePasses = true;
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).includes("turnstile")) return new Response(JSON.stringify({ success: turnstilePasses }));
    return new Response(null, { status: 204 });
  };
});

const form = (fields) => { const f = new FormData(); for (const [k, v] of Object.entries(fields)) f.append(k, v); return f; };
const post = (path, fields, ip = "1.2.3.4") => worker.fetch(new Request(`https://signup.example${path}`, { method: "POST", body: form(fields), headers: { "CF-Connecting-IP": ip } }), env);
const get = (path) => worker.fetch(new Request(`https://signup.example${path}`), env);
const signup = (email, extra = {}) => post("/subscribe", { email, morning: "on", evening: "on", "cf-turnstile-response": "ok", ...extra });

test("the form has the bot check and a strict content policy", async () => {
  const r = await get("/");
  const html = await r.text();
  assert.equal(r.status, 200);
  assert.match(html, /data-sitekey="site-key"/);
  assert.match(r.headers.get("Content-Security-Policy"), /default-src 'none'/);
});

test("signing up stores a pending entry and asks GitHub to send the confirmation", async () => {
  const r = await signup("Friend@Example.com");
  assert.equal(r.status, 200);
  const p = await env.SUBS.getWithMetadata("pending:friend@example.com");
  assert.equal(p.value, "1");
  assert.equal(p.metadata.m, true); assert.equal(p.metadata.e, true); assert.equal(p.metadata.sent, false);
  assert.ok(p.metadata.t.length >= 20);
  const dispatch = calls.find(c => c.url.includes("/actions/workflows/dailypicks.yml/dispatches"));
  assert.ok(dispatch, "GitHub was asked to send the confirmation");
  assert.equal(JSON.parse(dispatch.init.body).inputs.edition, "confirm");
});

test("bad input, failed bot checks and floods are refused", async () => {
  assert.equal((await signup("not-an-email")).status, 400);
  assert.equal((await signup("a@example.com\nBcc: x@example.com")).status, 400);
  assert.equal((await post("/subscribe", { email: "a@example.com", "cf-turnstile-response": "ok" })).status, 400, "no edition chosen");
  turnstilePasses = false;
  assert.equal((await signup("b@example.com")).status, 400);
  assert.equal(await env.SUBS.get("pending:b@example.com"), null);
  turnstilePasses = true;
  for (let i = 0; i < 5; i++) await signup(`p${i}@example.com`);
  assert.equal((await signup("p9@example.com")).status, 429, "six sign-ups an hour from one address are too many");
});

test("confirming needs a button press and the right token", async () => {
  await signup("friend@example.com");
  const t = (await env.SUBS.getWithMetadata("pending:friend@example.com")).metadata.t;
  const page = await get(`/confirm?e=friend%40example.com&t=${t}`);
  assert.match(await page.text(), /<form method="post" action="\/confirm">/);
  assert.equal(await env.SUBS.get("sub:friend@example.com"), null, "opening the link alone changes nothing");
  assert.equal((await post("/confirm", { e: "friend@example.com", t: "wrong-token-wrong-token" })).status, 400);
  assert.equal((await post("/confirm", { e: "friend@example.com", t })).status, 200);
  const sub = await env.SUBS.getWithMetadata("sub:friend@example.com");
  assert.equal(sub.metadata.t, t); assert.equal(sub.metadata.src, "signup");
  assert.equal(await env.SUBS.get("pending:friend@example.com"), null);
});

test("unsubscribing works from our page and from a mail app's one-click POST", async () => {
  await env.SUBS.put("sub:a@example.com", "1", { metadata: { t: "tok-aaaaaaaaaaaaaaaaaaaaaa", m: true, e: true } });
  await env.SUBS.put("sub:b@example.com", "1", { metadata: { t: "tok-bbbbbbbbbbbbbbbbbbbbbb", m: true, e: true } });
  assert.equal((await post("/unsubscribe", { e: "a@example.com", t: "tok-wrong" })).status, 400);
  assert.notEqual(await env.SUBS.get("sub:a@example.com"), null);
  assert.equal((await post("/unsubscribe", { e: "a@example.com", t: "tok-aaaaaaaaaaaaaaaaaaaaaa" })).status, 200);
  assert.equal(await env.SUBS.get("sub:a@example.com"), null);
  assert.notEqual(await env.SUBS.get("unsub:a@example.com"), null);
  const oneClick = await worker.fetch(new Request("https://signup.example/unsubscribe?e=b%40example.com&t=tok-bbbbbbbbbbbbbbbbbbbbbb",
    { method: "POST", body: form({ "List-Unsubscribe": "One-Click" }) }), env);
  assert.equal(oneClick.status, 200);
  assert.equal(await env.SUBS.get("sub:b@example.com"), null);
});

test("signing up again after unsubscribing works; an existing subscriber is told so", async () => {
  await env.SUBS.put("sub:c@example.com", "1", { metadata: { t: "x".repeat(24) } });
  assert.match(await (await signup("c@example.com")).text(), /already subscribed/);
  await env.SUBS.put("unsub:d@example.com", "1", {});
  await signup("d@example.com");
  const t = (await env.SUBS.getWithMetadata("pending:d@example.com")).metadata.t;
  await post("/confirm", { e: "d@example.com", t });
  assert.equal(await env.SUBS.get("unsub:d@example.com"), null);
  assert.notEqual(await env.SUBS.get("sub:d@example.com"), null);
});

test("addresses are normalised; tokens must match exactly", async () => {
  await signup("  MiXeD@Example.COM ");
  const p = await env.SUBS.getWithMetadata("pending:mixed@example.com");
  assert.equal(p.value, "1");
  assert.equal((await post("/confirm", { e: "mixed@example.com", t: p.metadata.t.slice(0, -1) + "x" })).status, 400);
  assert.equal((await post("/confirm", { e: "mixed@example.com", t: "" })).status, 400);
});
