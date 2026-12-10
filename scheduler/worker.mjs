// No public HTTP endpoint. UTC epoch minutes keep the cadence through DST.
const bots = [
  {offset: 25, repo: "tvinpick/science-channel", token: "EDITOR_TOKEN", target: "review", mode: "all"},
  {offset: 2, repo: "supporttunesense-tech/animal-facts", token: "SCOUT_TOKEN", target: "monitor", mode: "news"},
];

export async function tick(timestamp, env, send = fetch) {
  const minute = Math.floor(timestamp / 60000);
  const bot = bots.find(entry => minute % 45 === entry.offset);
  if (!bot) return;
  if (!env[bot.token]) throw new Error("Missing scheduler secret " + bot.token);
  const url = "https://api.github.com/repos/" + bot.repo + "/actions/workflows/post.yml/dispatches";
  const request = {
    method: "POST", redirect: "error",
    headers: {Authorization: "Bearer " + env[bot.token], "User-Agent": "Bayreuth24-scheduler",
      Accept: "application/vnd.github+json", "Content-Type": "application/json"},
    body: JSON.stringify({ref: "main", inputs: {target: bot.target, mode: bot.mode, timer_slot: String(minute)}})
  };
  // Duplicate dispatches after ambiguous failures are coalesced inside each repo.
  for (let attempt = 0; attempt < 2; attempt++) {
    let response;
    try { response = await send(url, {...request, signal: AbortSignal.timeout(8000)}); }
    catch (error) {
      // Do not log request headers, tokens or response bodies.
      console.warn("timer dispatch network failure", {repo:bot.repo, slot:minute, attempt:attempt+1});
      if (attempt) throw error;
      continue;
    }
    console.log("timer dispatch response", {repo:bot.repo, slot:minute, attempt:attempt+1, status:response.status ?? "ok"});
    if (response.ok) return;
    if (attempt || response.status < 500) throw new Error(bot.repo + ": HTTP " + response.status);
  }
}
export default { scheduled(event, env, ctx) { ctx.waitUntil(tick(event.scheduledTime, env)); } };
