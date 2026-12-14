// Байройт 24 — бесплатный Cloudflare Worker.
// 1) Каждые 10 минут проверяет ленты новостей и запускает редакцию на GitHub только когда есть новое
//    (и не реже раза в 2 часа), а также утренний прогноз и вечерние итоги по времени Берлина.
// 2) Мгновенно обрабатывает кнопки «В канал» / «Отклонить» / «Выбрать время» в личке бота
//    и выпускает запланированные посты (таймер раз в минуту: `* * * * *`; можно и раз в 10 минут).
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
    if (await scheduleFromText(env, m)) return;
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

// ---------- публикация ----------

const titleOf = msg => (msg.caption || msg.text || "").split("\n")[0].slice(0, 150);

async function publishDraft(env, d) {
  // d = {id, chat, msg, rows}: копия черновика в канал. null — уже был в канале.
  if (await env.KV.get("pub:" + d.id)) return null;
  await env.KV.put("pub:" + d.id, "pending", { expirationTtl: 30 * 86400 });
  let res;
  try {
    res = await tg(env, "copyMessage", { chat_id: env.CHANNEL || "@Bayreuth24", from_chat_id: d.chat,
                                         message_id: d.msg, reply_markup: { inline_keyboard: d.rows } });
  } catch (e) {
    await env.KV.delete("pub:" + d.id);
    throw e;
  }
  const link = `https://t.me/${(env.CHANNEL || "@Bayreuth24").replace("@", "")}/${res.message_id}`;
  await env.KV.put("pub:" + d.id, link, { expirationTtl: 30 * 86400 });
  await tg(env, "editMessageReplyMarkup", { chat_id: d.chat, message_id: d.msg,
    reply_markup: { inline_keyboard: [[{ text: "✅ Опубликовано — открыть", url: link }], ...d.rows] } });
  await dropSchedule(env, d.id);
  return link;
}

async function record(env, id, title, link) {
  try { await recordPublished(env, { id, title, link, ts: Math.floor(Date.now() / 1000) }); }
  catch (e) { console.log("record failed", String(e)); }
}

// ---------- публикация по расписанию ----------
// Редактор жмёт «🕒 Выбрать время» под черновиком; пост ждёт в KV (ключ schedule) и выходит по таймеру.
// Таймер раз в минуту — пост выходит минута в минуту; раз в 10 минут — с опозданием до 10 минут.

const SLOTS = ["07:30", "12:00", "17:00", "19:00"];
const MAX_AHEAD = 14 * 86400e3;
const pad = n => String(n).padStart(2, "0");

export function berlinTime(y, mo, d, h, mi) {
  // Время по Берлину → миллисекунды UTC (с учётом летнего и зимнего времени).
  const want = Date.UTC(y, mo - 1, d, h, mi);
  let guess = want;
  for (let i = 0; i < 2; i++) {
    const p = berlin(new Date(guess));
    const [py, pm, pd] = p.day.split("-").map(Number);
    const [ph, pmi] = p.hm.split(":").map(Number);
    guess += want - Date.UTC(py, pm - 1, pd, ph, pmi);
  }
  return guess;
}

function berlinDate(ts, plus = 0) {
  const [y, m, d] = berlin(new Date(ts)).day.split("-").map(Number);
  const t = new Date(Date.UTC(y, m - 1, d + plus));
  return [t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate()];
}

export function whenLabel(at, now) {
  const a = berlin(new Date(at));
  const [ty, tm, td] = berlinDate(now, 1);
  const day = a.day === berlin(new Date(now)).day ? "сегодня"
    : a.day === `${ty}-${pad(tm)}-${pad(td)}` ? "завтра" : `${a.day.slice(8)}.${a.day.slice(5, 7)}`;
  return `${day} в ${a.hm}`;
}

export function parseWhen(text, now) {
  // «18:45», «в 9.30», «завтра 9:30», «16.12 8:00», «через 2 ч», «через 40 мин» → миллисекунды или null.
  const t = String(text || "").trim().toLowerCase().replace(/\s+/g, " ");
  let m = /^через (\d{1,3}) ?(мин|минут[уы]?|ч|час|часа|часов)\.?$/.exec(t);
  if (m) return now + Number(m[1]) * (m[2].startsWith("ч") ? 3600e3 : 60e3);
  m = /^(сегодня |завтра |послезавтра )?(?:в )?(\d{1,2})[:.](\d{2})$/.exec(t);
  if (m) {
    const [h, mi] = [Number(m[2]), Number(m[3])];
    if (h > 23 || mi > 59) return null;
    const plus = { "завтра ": 1, "послезавтра ": 2 }[m[1] || ""] || 0;
    let at = berlinTime(...berlinDate(now, plus), h, mi);
    if (!m[1] && at <= now) at = berlinTime(...berlinDate(now, 1), h, mi);  // время уже прошло → завтра
    return at;
  }
  m = /^(\d{1,2})\.(\d{1,2})\.?(?: в)? (\d{1,2})[:.](\d{2})$/.exec(t);
  if (m) {
    const [d, mo, h, mi] = m.slice(1).map(Number);
    if (d < 1 || d > 31 || mo < 1 || mo > 12 || h > 23 || mi > 59) return null;
    const [y, nowMonth] = berlinDate(now);
    return berlinTime(mo < nowMonth ? y + 1 : y, mo, d, h, mi);  // декабрь → январь: следующий год
  }
  return null;
}

export function draftRows(id) {
  return [[{ text: "✅ В канал", callback_data: "pub:" + id }, { text: "❌ Отклонить", callback_data: "rej:" + id }],
          [{ text: "🕒 Выбрать время", callback_data: "when:" + id }]];
}

export function scheduledRows(id, label) {
  return [[{ text: `🕒 Выйдет ${label} · отменить`, callback_data: "unat:" + id }],
          [{ text: "✅ В канал сейчас", callback_data: "pub:" + id }, { text: "❌ Отклонить", callback_data: "rej:" + id }]];
}

export function timeChoices(id, now) {
  const at = (ms, text) => ({ text, callback_data: `at:${id}:${Math.round(ms / 60e3)}` });
  // «Через …» считается от момента нажатия, а не от открытия меню.
  const soon = [[30, "через 30 мин"], [60, "через 1 ч"], [120, "через 2 ч"]]
    .map(([min, text]) => ({ text, callback_data: `in:${id}:${min}` }));
  const slots = [];
  for (const [plus, word] of [[0, ""], [1, "завтра "]]) {
    for (const hm of SLOTS) {
      const [h, mi] = hm.split(":").map(Number);
      const ms = berlinTime(...berlinDate(now, plus), h, mi);
      if (ms > now + 15 * 60e3) slots.push(at(ms, word + hm));
    }
  }
  const picked = slots.slice(0, 6);
  const rows = [soon];
  for (let i = 0; i < picked.length; i += 3) rows.push(picked.slice(i, i + 3));
  rows.push([{ text: "✏️ Своё время", callback_data: "own:" + id }, { text: "↩️ Назад", callback_data: "back:" + id }]);
  return rows;
}

async function loadSchedule(env) {
  try { return JSON.parse((await env.KV.get("schedule")) || "[]"); } catch (e) { return []; }
}

async function dropSchedule(env, id) {
  const rows = await loadSchedule(env);
  const left = rows.filter(r => r.id !== id);
  if (left.length !== rows.length) await env.KV.put("schedule", JSON.stringify(left));
}

async function scheduleDraft(env, d, at, now) {
  // d = {id, chat, msg, rows, title}. Возвращает подпись времени или текст ошибки (err).
  if (await env.KV.get("pub:" + d.id)) return { err: "Уже в канале" };
  if (at < now + 60e3) return { err: "Это время уже прошло — выбери другое" };
  if (at > now + MAX_AHEAD) return { err: "Можно запланировать не дальше чем на 2 недели" };
  const rows = (await loadSchedule(env)).filter(r => r.id !== d.id);
  rows.push({ ...d, at });
  await env.KV.put("schedule", JSON.stringify(rows));
  const label = whenLabel(at, now);
  await tg(env, "editMessageReplyMarkup", { chat_id: d.chat, message_id: d.msg,
    reply_markup: { inline_keyboard: [...scheduledRows(d.id, label), ...d.rows] } });
  return { label };
}

export async function scheduleFromText(env, m, now = Date.now()) {
  // Редактор нажал «✏️ Своё время» и прислал время сообщением.
  const pending = m.text && (await env.KV.get("await_time"));
  if (!pending) return false;
  const at = parseWhen(m.text, now);
  const say = text => tg(env, "sendMessage", { chat_id: m.chat.id, text, reply_parameters: { message_id: m.message_id } });
  if (at === null) {
    if (!/\d{1,2}[:.]\d{2}|через/i.test(m.text)) return false;  // это не время — обычная обработка
    await say("Не понял время. Примеры: 18:45, завтра 9:30, 16.12 8:00, через 2 ч");
    return true;
  }
  const res = await scheduleDraft(env, JSON.parse(pending), at, now);
  if (res.err) {
    await say("⚠️ " + res.err);
    return true;
  }
  await env.KV.delete("await_time");
  await say(`🕒 Пост выйдет ${res.label}`);
  return true;
}

export async function publishDue(env, now) {
  // Из таймера: выпустить посты, время которых пришло.
  const due = (await loadSchedule(env)).filter(r => r.at <= now + 30e3);
  let done = 0;
  for (const r of due) {
    try {
      const link = await publishDraft(env, r);
      if (!link) { await dropSchedule(env, r.id); continue; }
      done++;
      await tg(env, "sendMessage", { chat_id: r.chat, text: "🕒 Опубликовано по расписанию", disable_notification: true,
                                     reply_parameters: { message_id: r.msg, allow_sending_without_reply: true } });
      await record(env, r.id, r.title, link);
    } catch (e) {
      console.log("scheduled publish failed", r.id, String(e));
      const rows = await loadSchedule(env);
      const row = rows.find(x => x.id === r.id);
      if (!row) continue;
      row.fail = (row.fail || 0) + 1;
      if (row.fail >= 3) {
        await env.KV.put("schedule", JSON.stringify(rows.filter(x => x.id !== r.id)));
        await tg(env, "sendMessage", { chat_id: r.chat, text: "⚠️ Не получилось опубликовать по расписанию: " + String(e).slice(0, 150),
                                       reply_parameters: { message_id: r.msg, allow_sending_without_reply: true } });
        await tg(env, "editMessageReplyMarkup", { chat_id: r.chat, message_id: r.msg,
                                                  reply_markup: { inline_keyboard: [...draftRows(r.id), ...r.rows] } });
      } else {
        await env.KV.put("schedule", JSON.stringify(rows));
      }
    }
  }
  return done;
}

export async function onCallback(env, q, now = Date.now()) {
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
  const answer = (text, alert = false) => tg(env, "answerCallbackQuery", { callback_query_id: q.id, text, show_alert: alert });
  const setRows = rows => tg(env, "editMessageReplyMarkup", { chat_id: msg.chat.id, message_id: msg.message_id,
                                                              reply_markup: { inline_keyboard: [...rows, ...publicRows] } });
  const draft = { id, chat: msg.chat.id, msg: msg.message_id, rows: publicRows, title: titleOf(msg) };
  if (action === "pub") {
    let link;
    try {
      link = await publishDraft(env, draft);
    } catch (e) {
      await answer("Ошибка: " + String(e).slice(0, 150), true);
      return;
    }
    if (!link) return answer("Уже в канале");
    await answer("Опубликовано");
    await record(env, id, draft.title, link);
    return;
  }
  if (action === "rej") {
    await dropSchedule(env, id);
    await setRows([[{ text: "❌ Отклонено · всё же в канал", callback_data: "pub:" + id }]]);
    return answer("Отклонено");
  }
  if (action === "when") {
    if (await env.KV.get("pub:" + id)) return answer("Уже в канале");
    await setRows(timeChoices(id, now));
    return answer("Когда опубликовать?");
  }
  if (action === "back") {
    await setRows(draftRows(id));
    return answer("");
  }
  if (action === "at" || action === "in") {
    const [did, minutes] = id.split(":");
    const at = action === "in" ? now + Number(minutes) * 60e3 : Number(minutes) * 60e3;
    const res = await scheduleDraft(env, { ...draft, id: did }, at, now);
    return res.err ? answer(res.err, true) : answer("Пост выйдет " + res.label);
  }
  if (action === "unat") {
    await dropSchedule(env, id);
    await setRows(draftRows(id));
    return answer("Расписание отменено");
  }
  if (action === "own") {
    await env.KV.put("await_time", JSON.stringify(draft), { expirationTtl: 900 });
    await tg(env, "sendMessage", { chat_id: msg.chat.id, reply_parameters: { message_id: msg.message_id },
      text: "🕒 Пришли время публикации сообщением, например: 18:45, завтра 9:30, 16.12 8:00 или через 2 ч" });
    return answer("Жду время");
  }
  await tg(env, "answerCallbackQuery", { callback_query_id: q.id });
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil((async () => {
      const ts = event.scheduledTime;
      try { console.log("scheduled posts", await publishDue(env, ts)); }
      catch (e) { console.log("schedule failed", String(e)); }
      // Таймер раз в минуту: поиск новостей по-прежнему раз в 10 минут.
      const everyMinute = String(event.cron || "").trim().startsWith("* ");
      if (!everyMinute || new Date(ts).getUTCMinutes() % 10 === 0) console.log("tick", await tick(env, ts));
    })());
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
