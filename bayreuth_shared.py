"""Shared editorial history. GitHub Contents API compare-and-swap, fail closed."""
import base64
import copy
import hashlib
import html
import json
import re
import time
import uuid

import requests
from bs4 import BeautifulSoup
from science_sources import env, canonical_url, normalized, similar_title, article_fingerprint, log

API = "https://api.github.com/repos/tvinpick/bayreuth24-shared/contents/history.json"
BRANCH = "main"

class SharedUnavailable(RuntimeError):
    pass

def telegram_link(result):
    if not isinstance(result, dict):
        return ""
    mid, chat = result.get("message_id"), result.get("chat", {})
    if type(mid) is not int or mid <= 0 or not isinstance(chat, dict):
        return ""
    username = chat.get("username", "")
    if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
        return f"https://t.me/{username}/{mid}"
    cid = str(chat.get("id", ""))
    if re.fullmatch(r"-100[0-9]+", cid):
        return f"https://t.me/c/{cid[4:]}/{mid}"
    return ""

def valid_link(link):
    return isinstance(link, str) and bool(re.fullmatch(r"https://t\.me/(?:[A-Za-z0-9_]{5,32}|c/[0-9]+)/[1-9][0-9]*", link))

def validate(doc):
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("records"), list) or not isinstance(doc.get("legacy"), dict):
        raise SharedUnavailable("Неверный формат общей истории")
    ids = set()
    for r in doc["records"]:
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or r["id"] in ids:
            raise SharedUnavailable("Неверная запись общей истории")
        ids.add(r["id"])
    return doc

class SharedHistory:
    def __init__(self):
        token = env("SHARED_HISTORY_TOKEN")
        if not token:
            raise SharedUnavailable("SHARED_HISTORY_TOKEN не настроен")
        self.headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"}
        self.doc, self.sha = None, None

    def request(self, method, **kwargs):
        try:
            return requests.request(method, API, headers=self.headers, timeout=(5, 15),
                                    allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise SharedUnavailable("Общая история: сетевой сбой") from None

    def read(self):
        r = self.request("GET", params={"ref": BRANCH})
        if r.status_code != 200:
            raise SharedUnavailable("Общая история: HTTP " + str(r.status_code))
        try:
            data = r.json()
            if data.get("encoding") != "base64" or not re.fullmatch(r"[0-9a-f]{40}", data["sha"]):
                raise ValueError("Invalid content")
            doc = validate(json.loads(base64.b64decode(data["content"])))
        except (ValueError, KeyError, TypeError):
            raise SharedUnavailable("Общая история: файл повреждён") from None
        self.doc, self.sha = doc, data["sha"]
        return doc

    def write(self, doc, sha):
        data = {"message": "Update editorial event history", "branch": BRANCH, "sha": sha,
                "content": base64.b64encode(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()).decode()}
        r = self.request("PUT", json=data)
        if r.status_code == 409 or r.status_code == 422:
            return False
        if r.status_code != 200:
            raise SharedUnavailable("Запись общей истории: HTTP " + str(r.status_code))
        try:
            self.sha = r.json()["content"]["sha"]
        except (KeyError, ValueError, TypeError):
            raise SharedUnavailable("Запись истории не подтверждена") from None
        self.doc = doc
        return True

    def check(self, owner):
        for _ in range(3):
            doc = copy.deepcopy(self.read())
            doc.setdefault("checks", {})[owner] = int(time.time())
            if self.write(doc, self.sha):
                log("Shared history read/write check: OK (" + owner + ")")
                return
        raise SharedUnavailable("Конфликт проверки общей истории")

    def mark(self, rid, status, link=""):
        for _ in range(3):
            doc = copy.deepcopy(self.read())
            record = next((r for r in doc["records"] if r["id"] == rid), None)
            if record is None:
                raise SharedUnavailable("Запись события отсутствует")
            if record.get("status") == "published" and status != "published":
                return
            if status == "scout" and (record.get("owner") != "scout" or record.get("status") != "reserved"):
                return
            record["status"] = status
            if status == "published" and valid_link(link):
                record["link"] = link
            if self.write(doc, self.sha):
                return
        raise SharedUnavailable("Конфликт изменения общей истории")

    def recover_editor(self, state, now=None):
        """Only release a modern intent which never reached the durable outbox."""
        now = time.time() if now is None else now
        protected = set(state.get("pending", {})) | set(state.get("shared_updates", {}))
        protected.update(state.get("published_messages", {}))
        doc = copy.deepcopy(self.read())
        changed = False
        for row in doc["records"]:
            if (row.get("owner") == "editor" and row.get("status") == "reserved"
                    and row.get("outbox_protocol") == 1 and row["id"] not in protected
                    and 0 < row.get("created", 0) <= now - 1800
                    and row.get("fp") not in state.get("article_fingerprints", [])):
                row["status"] = "retryable"
                row["released_at"] = now
                changed = True
        if changed and not self.write(doc, self.sha):
            raise SharedUnavailable("Конфликт восстановления резерва")

    def reserve(self, article, post, owner, expected_sha=None):
        # No retry against an unaudited snapshot: another writer could have
        # registered the same event with different words during the AI audit.
        if expected_sha is None:
            expected_sha = self.sha
        doc = copy.deepcopy(self.read())
        if self.sha != expected_sha:
            log("Общая история изменилась: новость отложена")
            return None
        records = doc["records"]
        url, fp = canonical_url(article["url"]), article_fingerprint(article["text"])
        if not url or not fp:
            return None
        reconsider = post.get("reconsidered_id")
        rejected = next((r for r in records if r["id"] == reconsider and r.get("url") == url
                         and r.get("status") in ("rejected", "expired")), None)
        if reconsider and rejected is None:
            return None
        previous = post.get("shared_previous", "")
        parent = next((r for r in records if r["id"] == previous and r.get("status") == "published" and valid_link(r.get("link"))), None)
        if previous and parent is None:
            return None
        legacy = doc["legacy"]
        # A scout signal is a handoff, not a publication. The editor must
        # re-audit it, then atomically claim the existing record.
        claimable = [r for r in records if owner == "editor" and (scout_handoff(r) or r.get("status") == "retryable") and (r.get("fp") == fp or r.get("url") == url
                     or similar_title(r.get("event", ""), post["event"]))]
        if len(claimable) > 1:
            return None
        claim = claimable[0] if claimable else None
        if fp in legacy.get("fps", []) or any(r is not claim and r.get("fp") == fp for r in records):
            return None
        if not parent and url in legacy.get("urls", []):
            return None
        for r in records:
            if r is claim or (rejected and r.get("url") == url and r.get("status") in ("rejected", "expired")):
                continue
            same = r.get("url") == url or similar_title(r.get("event", ""), post["event"])
            if not same:
                continue
            # Only a verified update may supersede its published chain.
            if parent and r.get("status") in ("rejected", "expired") and (
                    r.get("previous") == parent["id"] or r.get("url") == parent.get("url")):
                continue  # fingerprint check above still blocks the old content
            if not parent or r.get("status") != "published":
                return None
            if r["id"] != parent["id"] and r.get("created", 0) > parent.get("created", 0):
                return None
        if not parent and any(similar_title(e, post["event"]) for e in legacy.get("events", [])):
            return None
        record = {"id": uuid.uuid4().hex[:24], "url": url, "fp": fp,
                  "title": article["title"], "event": post["event"], "place": post["place"],
                  "topic": post["topic"], "summary": "\n".join(post["paragraphs"])[:2000],
                  "status": "reserved", "owner": owner, "created": time.time(),
                  "previous": previous, "link": ""}
        if reconsider:
            record["reconsidered_id"] = reconsider
        if owner == "editor":
            record["outbox_protocol"] = 1
        if claim is not None:
            record["id"] = claim["id"]
            if claim.get("status") == "retryable":
                record["prior_reservations"] = [*claim.get("prior_reservations", []),
                    {k: v for k, v in claim.items() if k not in ("prior_reservations", "scout_origin")}]
                record["recovered_at"] = time.time()
                if "scout_origin" in claim:
                    record["scout_origin"] = claim["scout_origin"]
            else:
                record["scout_origin"] = copy.deepcopy(claim)
            records[records.index(claim)] = record
        else:
            records.append(record)
        if not self.write(doc, expected_sha):
            log("Общая история: конфликт записи, новость отложена")
            return None
        return record

def scout_handoff(record, now=None):
    """Recover a scout reservation after its workflow's 20 minute timeout."""
    now = time.time() if now is None else now
    created = record.get("created")
    return record.get("owner") == "scout" and (
        record.get("status") == "scout" or
        (record.get("status") == "reserved" and isinstance(created, (int, float))
         and 0 < created <= now - 1800))


def scan_state(state, doc, owner="editor"):
    s = copy.deepcopy(state)
    records = [r for r in doc["records"] if not (owner == "editor" and
               (scout_handoff(r) or r.get("status") == "retryable"))]
    published = {r.get("url") for r in records if r.get("status") == "published" and valid_link(r.get("link"))}
    # A rejected/expired draft blocks its exact fingerprint, not every future
    # version of a URL that already has a confirmed publication.
    blocked = {r.get("url") for r in records if r.get("status") not in ("published", "rejected", "expired")}
    rejected = {r.get("url") for r in records if r.get("status") in ("rejected", "expired")}
    revisit = (published | rejected) - blocked
    legacy = doc["legacy"]
    for field, legacyfield, recordfield in (("urls","urls","url"), ("titles","titles","title"),
                                            ("events","events","event"), ("article_fingerprints","fps","fp")):
        values = list(s.get(field, [])) + legacy.get(legacyfield, []) + [r.get(recordfield) for r in records]
        s[field] = list(dict.fromkeys(v for v in values if isinstance(v,str) and v))
    s["urls"] = [u for u in s["urls"] if u not in revisit]
    s["shared_revisit"] = sorted(revisit)
    s["scout_handoffs"] = [r for r in doc["records"] if owner == "editor" and (scout_handoff(r) or r.get("status") == "retryable")][-10:]
    s["shared_records"] = [{k:r.get(k,"") for k in ("id","url","title","event","place","topic","summary","status","link","created")}
                           for r in records[-80:]]
    return s

def update_context(state, article, post, audit):
    records = state.get("shared_records")
    if records is None:
        return True
    relation = audit.get("relation")
    reconsider = relation == "reconsider"
    if relation != "update" and not reconsider:
        if relation != "new":
            return False
        return not any(similar_title(post["event"],r.get("event","")) or article["url"] == r.get("url") for r in records)
    rid = audit.get("previous_id")
    old = next((r for r in records if r["id"] == rid and r.get("status") == "published" and valid_link(r.get("link"))), None)
    if reconsider:
        old = next((r for r in reversed(records) if r.get("url") == article["url"]
                    and r.get("status") in ("rejected", "expired")), None)
        if not old or old["id"] != rid:
            return False
    if old is None:
        return False
    quote = audit.get("change_quote")
    change = audit.get("material_change")
    if not isinstance(quote, str) or not isinstance(change, str) or len(normalized(quote).split()) < 4 or len(change.strip()) < 8:
        return False
    source = " " + normalized(article["title"] + " " + article["text"]) + " "
    if " " + normalized(quote) + " " not in source:
        return False
    if normalized(change) in normalized(old.get("summary","")):
        return False
    if reconsider:
        post["reconsidered_id"] = rid
        return True
    post["shared_previous"] = rid
    post["previous_link"] = old["link"]
    return True

def decorate_update(text, post):
    link = post.get("previous_link", "")
    if not valid_link(link):
        return text
    return '<b>🔄 ОБНОВЛЕНИЕ</b>\n\n' + text + '\n\n<a href="' + html.escape(link, quote=True) + '">Предыдущая новость</a>\n#Обновление'

def previous_buttons(buttons, text):
    # Keep the single clickable previous-news link in the message body.
    # Preserve source, map and editorial approval buttons.
    return buttons
