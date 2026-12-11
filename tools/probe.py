"""Fetch candidate source URLs and store raw bodies for offline parser work."""
import json, pathlib, re, sys, requests

UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131 Mobile Safari/537.36",
      "Accept-Language": "de-DE,de;q=0.9"}
out = pathlib.Path("probe"); out.mkdir(exist_ok=True)
summary = {}
for line in pathlib.Path(sys.argv[1]).read_text().split("\n"):
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    name, url = line.split(" ", 1)
    try:
        r = requests.get(url.strip(), headers=UA, timeout=(8, 25), allow_redirects=True)
        body = r.content[:600000]
        (out / (name + ".txt")).write_bytes(body)
        text = body.decode("utf-8", "ignore")
        summary[name] = {"url": url, "status": r.status_code, "final": r.url,
                         "type": r.headers.get("content-type", ""), "bytes": len(r.content),
                         "items": len(re.findall(r"<item[ >]|<entry[ >]", text))}
    except Exception as exc:
        summary[name] = {"url": url, "error": type(exc).__name__ + ": " + str(exc)[:200]}
    print(name, summary[name])
(out / "_summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
