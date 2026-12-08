// Bayreuth 24: authenticated, durable callback relay. Never publishes to Telegram.
const json = (body, status = 200) => Response.json(body, {status});
const equal = (a, b) => {
  if (typeof a !== "string" || typeof b !== "string" || !b || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
};
const now = () => Math.floor(Date.now() / 1000);
const validId = n => Number.isSafeInteger(n) && n >= 0;
const callbackAnswer = (id, text) => json({method: "answerCallbackQuery", callback_query_id: id, text});
async function dispatch(env) {
  const r = await fetch("https://api.github.com/repos/tvinpick/science-channel/actions/workflows/approve.yml/dispatches", {
    method: "POST",
    headers: {"Authorization": "Bearer " + env.GITHUB_DISPATCH_TOKEN,
      "Accept": "application/vnd.github+json", "Content-Type": "application/json",
      "User-Agent": "Bayreuth24-ApprovalRelay"},
    body: JSON.stringify({ref:"main"}), redirect: "error"
  });
  if (r.status !== 204 && r.status !== 200) throw new Error("dispatch failed");
}
async function retryPending(env) {
  const row = await env.DB.prepare("SELECT id FROM callbacks WHERE done=0 AND created<=? ORDER BY id LIMIT 1").bind(now()-120).first();
  if (row) await dispatch(env);
  await env.DB.prepare("DELETE FROM callbacks WHERE done=1 AND created<?").bind(now()-7*86400).run();
}
export default {
  async fetch(req, env) {
    try {
      const url = new URL(req.url);
      if (url.pathname === "/telegram" && req.method === "POST") {
        if (!equal(req.headers.get("X-Telegram-Bot-Api-Secret-Token"), env.TELEGRAM_WEBHOOK_SECRET)) return json({error:"forbidden"},403);
        if (!env.ADMIN_CHAT_ID || !env.GITHUB_DISPATCH_TOKEN) return json({error:"not configured"},503);
        if (Number(req.headers.get("content-length") || 0) > 65536) return json({error:"too large"},413);
        const raw = await req.text();
        if (raw.length > 65536) return json({error:"too large"},413);
        const update = JSON.parse(raw);
        const q = update.callback_query;
        if (!q || !validId(update.update_id) || typeof q.id !== "string") return json({ok:true});
        if (String(q.from?.id) !== env.ADMIN_CHAT_ID || String(q.message?.chat?.id) !== env.ADMIN_CHAT_ID)
          return callbackAnswer(q.id,"Нет доступа");
        if (!/^(pub|rej):[a-f0-9]{20,24}$/.test(q.data || ""))
          return callbackAnswer(q.id,"Кнопка уже обработана или недоступна");
        if (!validId(q.message?.message_id)) return json({ok:true});
        // Store only the fields needed by the existing Python approval handler.
        const payload = JSON.stringify({update_id:update.update_id, callback_query:{
          id:q.id, from:{id:q.from.id}, data:q.data,
          message:{message_id:q.message.message_id, chat:{id:q.message.chat.id}}
        }});
        await env.DB.prepare("INSERT OR IGNORE INTO callbacks(id,payload,created,done) VALUES(?,?,?,0)")
          .bind(update.update_id,payload,now()).run();
        const row = await env.DB.prepare("SELECT done FROM callbacks WHERE id=?").bind(update.update_id).first();
        if (!row) return json({error:"queue unavailable"},503);
        if (row.done) return callbackAnswer(q.id,"Уже обработано");
        // On failed dispatch, Telegram can retry the same durable event.
        // The scheduled recovery also retries stranded entries.
        await dispatch(env);
        return callbackAnswer(q.id,"Решение принято. Выполняется обработка.");
      }
      if (!equal(req.headers.get("Authorization"), env.QUEUE_TOKEN ? "Bearer " + env.QUEUE_TOKEN : null))
        return json({error:"forbidden"},403);
      if (url.pathname === "/queue" && req.method === "GET") {
        const {results} = await env.DB.prepare("SELECT payload FROM callbacks WHERE done=0 ORDER BY id LIMIT 100").all();
        return json(results.map(r=>JSON.parse(r.payload)));
      }
      if (url.pathname === "/ack" && req.method === "POST") {
        const {ids} = await req.json();
        if (!Array.isArray(ids) || ids.length>100 || !ids.every(validId)) return json({error:"invalid ids"},400);
        if (ids.length) await env.DB.batch([...new Set(ids)].map(id=>env.DB.prepare(
          "UPDATE callbacks SET done=1,payload=NULL WHERE id=?").bind(id)));
        return json({ok:true});
      }
      if (url.pathname === "/health" && req.method === "GET") {
        await env.DB.prepare("SELECT 1").first();
        return json({ok:true});
      }
      return json({error:"not found"},404);
    } catch {
      return json({error:"temporarily unavailable"},503);
    }
  },
  async scheduled(_event, env) {
    await retryPending(env);
  }
};
