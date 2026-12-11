// node worker/test_worker.mjs — проверка таймера и кнопок без сети.
import assert from "node:assert/strict";
import { berlin, fingerprint, tick, onCallback, editDraft } from "./worker.js";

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

// ---- предложка ----
import { onMessage } from "./worker.js";
calls.length = 0;
let copyId = 500;
globalThis.fetch = async (url, opts = {}) => {
  calls.push({ url: String(url), body: opts.body });
  const method = String(url).split("/").pop();
  const result = method === "copyMessage" ? { message_id: copyId++ } : method === "sendMessage" ? { message_id: 900 } : true;
  return Response.json({ ok: true, result });
};
const reader = { chat: { id: 777, type: "private" }, from: { id: 777, first_name: "Анна", username: "anna" }, message_id: 3, text: "Авария на Königsallee" };
await onMessage(env, reader);
const sent = calls.map(c => [c.url.split("/").pop(), JSON.parse(c.body || "{}")]);
assert.ok(sent[0][1].text.includes("Предложка") && sent[0][1].text.includes("@anna"));
assert.equal(sent[1][0], "copyMessage");
assert.equal(sent[1][1].reply_markup.inline_keyboard[0][0].callback_data, "tip:777:3");
assert.ok(sent.some(([m, b]) => m === "sendMessage" && b.chat_id === 777), "reader gets thanks");
assert.equal(await env.KV.get("tipmsg:500"), "777");
// ответ редактора уходит читателю
calls.length = 0;
await onMessage(env, { chat: { id: 42, type: "private" }, message_id: 10, text: "Спасибо, где именно?", reply_to_message: { message_id: 500 } });
const relay = calls.find(c => c.url.endsWith("/copyMessage"));
assert.equal(JSON.parse(relay.body).chat_id, "777");
// публикация предложки в канал
calls.length = 0;
await onCallback(env, { id: "q9", from: { id: 42 }, data: "tip:777:3", message: { chat: { id: 42 }, message_id: 500, text: "Авария на Königsallee" } });
const pub = calls.find(c => c.url.endsWith("/sendMessage"));
assert.equal(JSON.parse(pub.body).chat_id, "@Bayreuth24");
assert.ok(JSON.parse(pub.body).text.includes("#ОтЧитателей"));
calls.length = 0;
await onCallback(env, { id: "q10", from: { id: 42 }, data: "tip:777:3", message: { chat: { id: 42 }, message_id: 500, text: "x" } });
assert.ok(!calls.some(c => c.url.endsWith("/sendMessage")), "no double publish");
// альбом: заголовок один раз
calls.length = 0;
for (const id of [20, 21]) await onMessage(env, { chat: { id: 888, type: "private" }, from: { id: 888 }, message_id: id, media_group_id: "g1", photo: [{}] });
assert.equal(calls.filter(c => c.url.endsWith("/sendMessage") && JSON.parse(c.body).text.includes("Предложка")).length, 1);
console.log("tips tests: ok");

// исправление черновика ответом
calls.length = 0;
const kb = [[{ text: "📢 В канал", callback_data: "pub:e1" }, { text: "✖️", callback_data: "rej:e1" }], [{ text: "🗺 Карта", url: "https://maps" }]];
await onMessage(env, { chat: { id: 42, type: "private" }, message_id: 11, text: "Исправленный текст",
  entities: [{ type: "text_link", offset: 0, length: 4, url: "https://x" }],
  reply_to_message: { message_id: 600, photo: [{}], caption: "старый", caption_entities: [{ type: "text_link", offset: 0, length: 3, url: "https://x" }], reply_markup: { inline_keyboard: kb } } });
let ed = calls.filter(c => c.url.endsWith("/editMessageCaption")).map(c => JSON.parse(c.body));
assert.equal(ed.length, 1);
assert.equal(ed[0].caption, "Исправленный текст");
assert.equal(ed[0].caption_entities[0].url, "https://x");
assert.deepEqual(ed[0].reply_markup.inline_keyboard, kb, "кнопки остаются");
assert.ok(!calls.some(c => c.url.endsWith("/copyMessage")), "читателю ничего не уходит");
// уже опубликован: правится и в канале, без потерянных ссылок — предупреждение
calls.length = 0;
const kb2 = [[{ text: "✅ Опубликовано — открыть", url: "https://t.me/Bayreuth24/123" }], [{ text: "🗺 Карта", url: "https://maps" }]];
await editDraft(env, { message_id: 12, text: "Новый",
  reply_to_message: { message_id: 601, photo: [{}], caption: "c", caption_entities: [{ type: "text_link", offset: 0, length: 1, url: "u" }], reply_markup: { inline_keyboard: kb2 } } });
ed = calls.filter(c => c.url.endsWith("/editMessageCaption")).map(c => JSON.parse(c.body));
assert.equal(ed.length, 2);
assert.equal(ed[1].chat_id, "@Bayreuth24");
assert.equal(ed[1].message_id, 123);
assert.deepEqual(ed[1].reply_markup.inline_keyboard, [[{ text: "🗺 Карта", url: "https://maps" }]]);
const note = calls.filter(c => c.url.endsWith("/sendMessage")).map(c => JSON.parse(c.body).text).pop();
assert.ok(note.includes("в канале") && note.includes("Пропали ссылки"));
// слишком длинный текст под фото
calls.length = 0;
await editDraft(env, { message_id: 13, text: "я".repeat(1100), reply_to_message: { message_id: 602, photo: [{}], reply_markup: { inline_keyboard: kb } } });
assert.ok(!calls.some(c => c.url.endsWith("/editMessageCaption")));
console.log("edit tests: ok");
