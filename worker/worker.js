// Байройт 24 — бесплатный Cloudflare Worker.
// 1) Каждые 10 минут проверяет ленты новостей и запускает редакцию на GitHub только когда есть новое
//    (и не реже раза в 2 часа), а также утренний прогноз и вечерние итоги по времени Берлина.
// 2) Мгновенно обрабатывает кнопки «В канал» / «Отклонить» в личке бота.
// 3) Предложка: читатели пишут боту, сообщения приходят редактору; ответ редактора уходит читателю.
// Секреты (Settings → Variables and Secrets): TELEGRAM_BOT_TOKEN, ADMIN_CHAT_ID, GITHUB_TOKEN, WEBHOOK_SECRET.
// Переменные: REPO (tvinpick/science-channel), CHANNEL (@Bayreuth24). Привязка KV: KV.

const FEEDS = [
  "https://news.google.com/rss/search?q=Bayreuth+when:1d&hl=de&gl=DE&ceid=DE:de",
  "https://news.google.com/rss/search?q=%22Landkreis+Bayreuth%22+when:1d&hl=de&gl=DE&ceid=DE:de",
  "https://www.polizei.bayern.de/rss/polizeiprasidium-oberfranken.xml",
  "https://www.bayreuth.de/feed/",
  "https://www.wiesentbote.de/kommune/bayreuth/feed/",
  "https://www.wiesentbote.de/kommune/landkreis-bayreuth/feed/",
];
const FULL_RUN_EVERY = 2 * 3600 * 1000;
const UA = { "User-Agent": "Mozilla/5.0 (compatible; Bayreuth24/2.0)" };

export function berlin(date) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Berlin", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date).map(p => [p.type, p.value]));
  return { day: `${parts.year}-${parts.month}-${parts.day}`, hm: `${parts.hour}:${parts.minute}` };
}

export function fingerprint(xml) {
  // Первые записи ленты (<item>/<entry>): их guid или ссылка.
  const ids = [];
  for (const part of xml.split(/<(?:item|entry)[\s>]/).slice(1, 13)) {
    const m = /<(?:guid|id|link)[^>]*>([^<]+)<\//.exec(part) || /<link[^>]*href="([^"]+)"/.exec(part);
    if (m && !ids.includes(m[1].trim())) ids.push(m[1].trim());
  }
  return ids.join("|");
}

async function dispatch(env, mode) {
  const r = await fetch(`https://api.github.com/repos/${env.REPO}/actions/workflows/bot.yml/dispatches`, {
    method: "POST",
    headers: { Authorization: "Bearer " + env.GITHUB_TOKEN, Accept: "application/vnd.github+json",
               "User-Agent": "Bayreuth24-worker", "Content-Type": "application/json" },
    body: JSON.stringify({ ref: "main", inputs: { mode } }),
  });
  if (!r.ok) throw new Error(`GitHub dispatch ${mode}: HTTP ${r.status}`);
  console.log("dispatch", mode);
}

export async function tick(env, ts) {
  const now = new Date(ts);
  const { day, hm } = berlin(now);
  if (hm >= "06:30" && hm < "08:00" && !(await env.KV.get("morning:" + day))) {
    await dispatch(env, "morning");
    await env.KV.put("morning:" + day, "1", { expirationTtl: 3 * 86400 });
    return "morning";
  }
  if (hm >= "20:00" && hm < "21:30" && !(await env.KV.get("evening:" + day))) {
    await dispatch(env, "evening");
    await env.KV.put("evening:" + day, "1", { expirationTtl: 3 * 86400 });
    return "evening";
  }
  const old = JSON.parse((await env.KV.get("fingerprints")) || "{}");
  const fresh = {};
  let changed = false;
  await Promise.all(FEEDS.map(async (url, i) => {
    try {
      const r = await fetch(url, { headers: UA, cf: { cacheTtl: 0 } });
      if (!r.ok) return;
      const fp = fingerprint(await r.text());
      fresh[i] = fp;
      if (fp && old[i] !== undefined && old[i] !== fp) changed = true;
    } catch (e) { console.log("feed error", url, String(e)); }
  }));
  const last = Number((await env.KV.get("last_news")) || 0);
  const due = changed || ts - last > FULL_RUN_EVERY;
  if (JSON.stringify(fresh) !== JSON.stringify(old)) await env.KV.put("fingerprints", JSON.stringify({ ...old, ...fresh }));
  if (!due) return "idle";
  await dispatch(env, "news");
  await env.KV.put("last_news", String(ts));
  return changed ? "news:changed" : "news:periodic";
}

async function tg(env, method, payload) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  const body = await r.json();
  if (!body.ok) throw new Error(`${method}: ${body.description || r.status}`);
  return body.result;
}

function b64(text) {
  const bytes = new TextEncoder().encode(text);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 8192) bin += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(bin);
}

async function recordPublished(env, row) {
  // Записываем в репозиторий state/published.json — по нему бот собирает «Итоги дня».
  const url = `https://api.github.com/repos/${env.REPO}/contents/state/published.json`;
  const headers = { Authorization: "Bearer " + env.GITHUB_TOKEN, Accept: "application/vnd.github+json",
                    "User-Agent": "Bayreuth24-worker" };
  for (let attempt = 0; attempt < 3; attempt++) {
    const cur = await fetch(url + "?ref=main", { headers });
    let rows = [], sha;
    if (cur.ok) {
      const file = await cur.json();
      sha = file.sha;
      const bytes = Uint8Array.from(atob(file.content.replace(/\n/g, "")), c => c.charCodeAt(0));
      rows = JSON.parse(new TextDecoder().decode(bytes) || "[]");
    }
    const cut = Date.now() / 1000 - 10 * 86400;
    rows = rows.filter(r => (r.ts || 0) > cut).filter(r => r.id !== row.id);
    rows.push(row);
    const put = await fetch(url, {
      method: "PUT", headers: { ...headers, "Content-Type": "application/json" },
      body: JSON.stringify({ message: "published: " + row.id, branch: "main", sha,
                             content: b64(JSON.stringify(rows, null, 1)) }),
    });
    if (put.ok) return;
    if (put.status !== 409 && put.status !== 422) throw new Error("GitHub contents: HTTP " + put.status);
  }
}

function esc(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

const TIP_FOOTER = "\n\n📨 Прислал читатель\n#Байройт24 #ОтЧитателей";

export async function onMessage(env, m) {
  if (!m.chat || m.chat.type !== "private") return;
  const admin = String(env.ADMIN_CHAT_ID);
  // Редактор отвечает (Reply) на сообщение читателя — ответ уходит читателю от имени бота.
  if (String(m.chat.id) === admin) {
    const target = m.reply_to_message && (await env.KV.get("tipmsg:" + m.reply_to_message.message_id));
    if (!target) {
      if (m.reply_to_message && m.text) await editDraft(env, m);
      return;
    }
    await tg(env, "copyMessage", { chat_id: target, from_chat_id: m.chat.id, message_id: m.message_id });
    await tg(env, "sendMessage", { chat_id: admin, text: "✅ Ответ отправлен читателю",
                                   reply_parameters: { message_id: m.message_id } });
    return;
  }
  const user = m.from || {};
  if (m.text && m.text.startsWith("/start")) {
    await tg(env, "sendMessage", { chat_id: m.chat.id, parse_mode: "HTML", text:
      "Привет! 👋 Это бот канала «Байройт 24» — новости Байройта и района на русском.\n\n" +
      "📸 Видели что-то важное — аварию, перекрытие, пожар, интересное событие? Пришлите сюда фото, видео " +
      "или пару слов: <b>что, где и когда</b>. Редакция посмотрит, самое важное попадёт в канал.\n\n" +
      "Ваше имя в канале не публикуется." });
    return;
  }
  // Защита от спама: не больше 30 сообщений в час от одного человека.
  const rateKey = "rate:" + user.id + ":" + Math.floor(Date.now() / 3600e3);
  const count = Number((await env.KV.get(rateKey)) || 0) + 1;
  await env.KV.put(rateKey, String(count), { expirationTtl: 7200 });
  if (count > 30) return;
  const album = m.media_group_id && (await env.KV.get("album:" + m.media_group_id));
  if (!album) {
    const who = [user.first_name, user.last_name].filter(Boolean).join(" ") || "без имени";
    const nick = user.username ? " @" + user.username : "";
    await tg(env, "sendMessage", { chat_id: admin, parse_mode: "HTML", text:
      `📨 <b>Предложка</b> от ${esc(who)}${esc(nick)} (id ${user.id})\nЧтобы ответить — нажми «Ответить» на сообщении ниже.` });
    if (m.media_group_id) await env.KV.put("album:" + m.media_group_id, "1", { expirationTtl: 3600 });
  }
  const copy = await tg(env, "copyMessage", { chat_id: admin, from_chat_id: m.chat.id, message_id: m.message_id,
    reply_markup: { inline_keyboard: [[{ text: "📢 В канал", callback_data: "tip:" + m.chat.id + ":" + m.message_id },
                                       { text: "✖️ Скрыть", callback_data: "tipx:0" }]] } });
  await env.KV.put("tipmsg:" + copy.message_id, String(m.chat.id), { expirationTtl: 30 * 86400 });
  const ackKey = "ack:" + user.id;
  if (!(await env.KV.get(ackKey))) {
    await tg(env, "sendMessage", { chat_id: m.chat.id, text: "Спасибо! Сообщение передано редакции «Байройт 24» 🙌" });
    await env.KV.put(ackKey, "1", { expirationTtl: 600 });
  }
}

const links = ents => (ents || []).filter(e => e.type === "text_link" || e.type === "url").length;

// Редактор отвечает (Reply) на черновик бота исправленным текстом — бот заменяет текст поста.
// Если пост уже в канале, он исправляется и там.
export async function editDraft(env, m) {
  const admin = String(env.ADMIN_CHAT_ID);
  const draft = m.reply_to_message;
  const rows = (draft.reply_markup && draft.reply_markup.inline_keyboard) || [];
  const isPhoto = Boolean(draft.photo || draft.video || draft.animation || draft.document);
  const say = text => tg(env, "sendMessage", { chat_id: admin, text, reply_parameters: { message_id: m.message_id } });
  if (isPhoto && m.text.length > 1024) {
    await say(`⚠️ Текст длиннее 1024 знаков (${m.text.length}) — Telegram не даст поставить его под фото. Сократи и пришли ещё раз.`);
    return;
  }
  const body = isPhoto ? { caption: m.text, caption_entities: m.entities || [] }
                       : { text: m.text, entities: m.entities || [], link_preview_options: { is_disabled: true } };
  const method = isPhoto ? "editMessageCaption" : "editMessageText";
  try {
    await tg(env, method, { chat_id: admin, message_id: draft.message_id, ...body, reply_markup: { inline_keyboard: rows } });
  } catch (e) {
    await say("⚠️ Не получилось исправить: " + String(e).slice(0, 200));
    return;
  }
  let where = "Черновик исправлен — теперь можно жать «В канал».";
  const channel = (env.CHANNEL || "@Bayreuth24").replace("@", "");
  const pubButton = rows.flat().find(b => b.url && b.url.startsWith(`https://t.me/${channel}/`) && b.text.startsWith("✅"));
  if (pubButton) {
    const postId = Number(pubButton.url.split("/").pop());
    const publicRows = rows.filter(row => row.every(b => b.url) && !row.includes(pubButton));
    try {
      await tg(env, method, { chat_id: "@" + channel, message_id: postId, ...body, reply_markup: { inline_keyboard: publicRows } });
      where = "Пост исправлен и в канале.";
    } catch (e) {
      where = "Черновик исправлен, а в канале не вышло: " + String(e).slice(0, 150);
    }
  }
  const lost = links(draft.caption_entities || draft.entities) - links(m.entities);
  await say("✏️ " + where + (lost > 0 ? `\n⚠️ Пропали ссылки (${lost}). Чтобы их сохранить — скопируй текст поста (долгое нажатие → Копировать), исправь и вставь.` : ""));
}

async function publishTip(env, q, msg, data) {
  // Копия сообщения читателя в канал с подписью «Прислал читатель».
  if (await env.KV.get("tippub:" + data)) {
    await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Уже в канале" });
    return;
  }
  const channel = env.CHANNEL || "@Bayreuth24";
  let res;
  if (msg.text) {
    res = await tg(env, "sendMessage", { chat_id: channel, text: msg.text + TIP_FOOTER });
  } else {
    res = await tg(env, "copyMessage", { chat_id: channel, from_chat_id: msg.chat.id, message_id: msg.message_id,
                                         caption: ((msg.caption || "").trim() + TIP_FOOTER).trim() });
  }
  const link = `https://t.me/${channel.replace("@", "")}/${res.message_id}`;
  await env.KV.put("tippub:" + data, link, { expirationTtl: 30 * 86400 });
  await tg(env, "editMessageReplyMarkup", { chat_id: msg.chat.id, message_id: msg.message_id,
    reply_markup: { inline_keyboard: [[{ text: "✅ Опубликовано — открыть", url: link }]] } });
  await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Опубликовано" });
}

export async function onCallback(env, q) {
  const msg = q.message || {};
  const data = q.data || "";
  if (String(q.from && q.from.id) !== String(env.ADMIN_CHAT_ID) || !data.includes(":") || !msg.chat) {
    await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Нет доступа" });
    return;
  }
  const [action, id] = data.split(/:(.*)/s);
  if (action === "tip") return publishTip(env, q, msg, data);
  if (action === "tipx") {
    await tg(env, "editMessageReplyMarkup", { chat_id: msg.chat.id, message_id: msg.message_id,
                                              reply_markup: { inline_keyboard: [] } });
    await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Скрыто" });
    return;
  }
  const markup = (msg.reply_markup && msg.reply_markup.inline_keyboard) || [];
  const publicRows = markup.filter(row => row.every(b => b.url));
  if (action === "pub") {
    const done = await env.KV.get("pub:" + id);
    if (done) {
      await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Уже в канале" });
      return;
    }
    await env.KV.put("pub:" + id, "pending", { expirationTtl: 30 * 86400 });
    let res;
    try {
      res = await tg(env, "copyMessage", { chat_id: env.CHANNEL || "@Bayreuth24", from_chat_id: msg.chat.id,
                                           message_id: msg.message_id, reply_markup: { inline_keyboard: publicRows } });
    } catch (e) {
      await env.KV.delete("pub:" + id);
      await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Ошибка: " + String(e).slice(0, 150), show_alert: true });
      return;
    }
    const link = `https://t.me/${(env.CHANNEL || "@Bayreuth24").replace("@", "")}/${res.message_id}`;
    await env.KV.put("pub:" + id, link, { expirationTtl: 30 * 86400 });
    await tg(env, "editMessageReplyMarkup", { chat_id: msg.chat.id, message_id: msg.message_id,
      reply_markup: { inline_keyboard: [[{ text: "✅ Опубликовано — открыть", url: link }], ...publicRows] } });
    await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Опубликовано" });
    const title = (msg.caption || msg.text || "").split("\n")[0].slice(0, 150);
    try { await recordPublished(env, { id, title, link, ts: Math.floor(Date.now() / 1000) }); }
    catch (e) { console.log("record failed", String(e)); }
    return;
  }
  if (action === "rej") {
    await tg(env, "editMessageReplyMarkup", { chat_id: msg.chat.id, message_id: msg.message_id,
      reply_markup: { inline_keyboard: [[{ text: "❌ Отклонено · всё же в канал", callback_data: "pub:" + id }], ...publicRows] } });
    await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Отклонено" });
    return;
  }
  await tg(env, "answerCallbackQuery", { callback_query_id: q.id });
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(tick(env, event.scheduledTime).then(r => console.log("tick", r)));
  },
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/telegram" && request.method === "POST") {
      if (request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) return new Response("no", { status: 403 });
      const update = await request.json();
      try {
        if (update.callback_query) await onCallback(env, update.callback_query);
        if (update.message) await onMessage(env, update.message);
      } catch (e) { console.log("update failed", String(e)); }
      return new Response("ok");
    }
    if (url.searchParams.get("key") !== env.WEBHOOK_SECRET) return new Response("Байройт 24", { status: 404 });
    if (url.pathname === "/setup") {
      const off = url.searchParams.get("off") === "1";
      const res = off
        ? await tg(env, "deleteWebhook", { drop_pending_updates: false })
        : await tg(env, "setWebhook", { url: `${url.origin}/telegram`, secret_token: env.WEBHOOK_SECRET,
                                         allowed_updates: ["callback_query", "message"], drop_pending_updates: false });
      return Response.json({ ok: true, webhook: off ? "выключен" : "включён", result: res });
    }
    if (url.pathname === "/run") {
      await dispatch(env, url.searchParams.get("mode") || "news");
      return Response.json({ ok: true, started: url.searchParams.get("mode") || "news" });
    }
    if (url.pathname === "/status") {
      const info = await tg(env, "getWebhookInfo", {});
      const me = await tg(env, "getMe", {});
      return Response.json({ bot: "@" + me.username, last_news: new Date(Number((await env.KV.get("last_news")) || 0)).toISOString(),
                             webhook: info.url ? "включён" : "выключен", pending: info.pending_update_count,
                             last_error: info.last_error_message || null });
    }
    return new Response("Байройт 24", { status: 404 });
  },
};
