"""Practical links from the article, never model-generated destinations."""
import html
import re
from urllib.parse import urljoin, urlsplit

from science_sources import clean, normalized

COUNTY = "landkreis-bayreuth.de"
WASTE_BASE = "https://www.landkreis-bayreuth.de/buergerservice/umwelt-und-abfallwirtschaft/abfallwirtschaft/"
STORE_HOSTS = {"play.google.com", "apps.apple.com"}
# These two official service pages were verified separately; only use when the
# county article actually mentions the corresponding service.
COUNTY_SERVICES = (
    (r"(?:abfuhrkalender|müllabfuhrkalender|abfuhrtermine)", "Abfuhrkalender", WASTE_BASE + "abfuhrkalender", "Календарь вывоза отходов"),
    (r"(?:abfall[\s-]*app|(?:kostenlose[nr]?\s+)?app\b)", "Abfall-App", WASTE_BASE + "abfall-app", "Официальное приложение"),
)


def host_of(url):
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def collect_services(soup, url, title, text, kind):
    result = []
    seen = set()
    original = normalized(title + " " + text)
    if not original:
        return result

    def add(destination, label, context, fixed_label=""):
        if destination in seen or len(result) >= 20:
            return
        seen.add(destination)
        result.append({"id": len(result), "url": destination, "label": label,
                       "context": context[:500], "fixed_label": fixed_label})

    host = host_of(url)
    if kind == "district" and host == COUNTY and re.search(r"abfuhr|abfall|müll", title, re.I):
        for pattern, label, destination, fixed_label in COUNTY_SERVICES:
            if re.search(pattern, title + " " + text, re.I):
                add(destination, label, title, fixed_label)

    for anchor in soup.select("a[href]"):
        if anchor.find_parent(["nav", "footer", "header", "aside"]):
            continue
        label = clean(anchor.get_text(" ", strip=True))
        if not 3 <= len(label) <= 150:
            continue
        parent = anchor.find_parent(["p", "li"])
        if not parent:
            continue
        context = clean(parent.get_text(" ", strip=True))
        if not 12 <= len(context) <= 1000 or normalized(context) not in original:
            continue
        raw = str(anchor.get("href", "")).strip()
        try:
            target = urljoin(url, raw)
            parsed = urlsplit(target)
            destination_host = host_of(target)
            if (parsed.scheme != "https" or parsed.username or parsed.password
                    or parsed.port not in (None, 443) or len(target) > 500):
                continue
        except ValueError:
            continue
        if destination_host != host and destination_host not in STORE_HOSTS:
            continue
        if target.split("#")[0].rstrip("/") == url.split("#")[0].rstrip("/"):
            continue
        if re.search(r"(?:login|logout|redirect|weiterleitung|impressum|datenschutz|cookie)", parsed.path, re.I):
            continue
        add(target, label, context)
    return result


def selected_services(post, article):
    by_id = {row["id"]: row for row in article.get("services", [])}
    picks = post.get("service_ids", [])
    if not isinstance(picks, list):
        return []
    output = []
    seen = set()
    for item in picks:
        if not isinstance(item, dict):
            continue
        ident, label = item.get("id"), item.get("label")
        if type(ident) is not int or ident not in by_id or ident in seen:
            continue
        if not isinstance(label, str) or not 3 <= len(label.strip()) <= 80:
            continue
        if re.search(r"[<>\r\n]|https?://", label):
            continue
        seen.add(ident)
        row = by_id[ident]
        output.append((row.get("fixed_label") or label.strip(), row["url"]))
        if len(output) >= 3:
            break
    return output


def public_phone(post, article):
    # Phone numbers are only included when explicitly identified as an
    # institutional public contact, never a private person's contact.
    if post.get("topic") in ("police", "fire"):
        return ""
    contact = post.get("public_phone")
    if not isinstance(contact, dict):
        return ""
    number, quote = contact.get("number"), contact.get("quote")
    if not isinstance(number, str) or not isinstance(quote, str):
        return ""
    if not re.fullmatch(r"(?:\+49|0)[0-9 ()/\-]{6,26}", number):
        return ""
    if number not in quote or normalized(quote) not in normalized(article["text"]):
        return ""
    if not re.search(r"amt|verwaltung|service|hotline|zentrale|beratung|abteilung|büro|telefon", quote, re.I):
        return ""
    digits = re.sub(r"\D", "", number)
    if number.startswith("+49"):
        national = digits[2:]
    else:
        national = digits[1:]
    if not 7 <= len(national) <= 13 or national.startswith(("15", "16", "17", "900")):
        return ""
    return "+49 " + national


def render_services(post, article):
    links = selected_services(post, article)
    phone = public_phone(post, article)
    if not links and not phone:
        return ""
    rows = ["<b>Полезная информация:</b>"]
    for label, url in links:
        rows.append(f'• <a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>')
    if phone:
        rows.append("Телефон ведомства: " + html.escape(phone))
    return "\n".join(rows)
