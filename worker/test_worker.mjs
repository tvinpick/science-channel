// node worker/test_worker.mjs — проверка таймера и кнопок без сети.
import assert from "node:assert/strict";
import { berlin, fingerprint, tick, onCallback } from "./worker.js";

class KV { constructor() { this.m = new Map(); }
  async get(k) { return this.m.has(k) ? this.m.get(k) : null; }
  async put(k, v) { this.m.set(k, v); } async delete(k) { this.m.delete(k); } }

const calls = [];
let feedVersion = "a";
globalThis.fetch = async (url, opts = {}) => {
  calls.push({ url: String(url), body: opts.body });
  const u = String(url);
  if (u.includes("/dispatches")) return new Response(null, { status: 204 });
  if (u.includes("api.telegram.org")) {
    const method = u.split("/").pop();
    const result = method === "copyMessage" ? { message_id: 77 } : true;
    return Response.json({ ok: true, result });
  }
  if (u.includes("/contents/")) return opts.method === "PUT" ? new Response("{}", { status: 201 }) : new Response("{}", { status: 404 });
  return new Response(`<rss><channel><link>feed</link><item><guid>${feedVersion}1</guid></item><item><guid>${feedVersion}2-long-id</guid></item></channel></rss>`);
};
const env = { KV: new KV(), REPO: "o/r", GITHUB_TOKEN: "t", TELEGRAM_BOT_TOKEN: "x", ADMIN_CHAT_ID: "42", CHANNEL: "@Bayreuth24" };

assert.deepEqual(berlin(new Date("2026-12-10T05:35:00Z")), { day: "2026-12-10", hm: "06:35" });
assert.deepEqual(berlin(new Date("2026-07-10T04:35:00Z")), { day: "2026-07-10", hm: "06:35" });
assert.equal(fingerprint("<link>feed</link><item><title>t</title><guid>abc1</guid></item><item><link>u2</link></item>"), "abc1|u2");

const noon = Date.parse("2026-12-10T11:00:00Z");
assert.equal(await tick(env, noon), "news:periodic");          // первый запуск
assert.equal(await tick(env, noon + 600e3), "idle");            // ничего нового
feedVersion = "b";
assert.equal(await tick(env, noon + 1200e3), "news:changed");   // новая запись в ленте
assert.equal(await tick(env, Date.parse("2026-12-10T05:40:00Z")), "morning");
assert.equal(await tick(env, Date.parse("2026-12-10T19:05:00Z")), "evening");
assert.notEqual(await tick(env, Date.parse("2026-12-10T19:15:00Z")), "evening");
const dispatched = calls.filter(c => c.url.includes("/dispatches")).map(c => JSON.parse(c.body).inputs.mode);
assert.deepEqual(dispatched.slice(0, 4), ["news", "news", "morning", "evening"]);

const msg = { chat: { id: 42 }, message_id: 5, caption: "🚧 Заголовок\n\nтекст",
  reply_markup: { inline_keyboard: [[{ text: "✅ В канал", callback_data: "pub:abc" }], [{ text: "Первоисточник", url: "https://x.de" }]] } };
calls.length = 0;
await onCallback(env, { id: "q1", from: { id: 42 }, data: "pub:abc", message: msg });
const copy = calls.find(c => c.url.endsWith("/copyMessage"));
assert.ok(copy, "copyMessage sent");
assert.deepEqual(JSON.parse(copy.body).reply_markup.inline_keyboard, [[{ text: "Первоисточник", url: "https://x.de" }]]);
assert.equal(await env.KV.get("pub:abc"), "https://t.me/Bayreuth24/77");
assert.ok(calls.some(c => c.url.includes("/contents/") && c.body && c.body.includes("published")));
calls.length = 0;
await onCallback(env, { id: "q2", from: { id: 42 }, data: "pub:abc", message: msg });
assert.ok(!calls.some(c => c.url.endsWith("/copyMessage")), "no double publish");
calls.length = 0;
await onCallback(env, { id: "q3", from: { id: 13 }, data: "pub:zzz", message: msg });
assert.ok(!calls.some(c => c.url.endsWith("/copyMessage")), "stranger cannot publish");
console.log("worker tests: ok");
