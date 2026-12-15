"""Офлайн-проверки редакции на сохранённых реальных страницах (10.12.2026)."""
import datetime as dt
import gzip
import pathlib
import unittest
from unittest import mock

from bot import config, events, post, sources, store
from bot.util import TZ

FIX = pathlib.Path(__file__).parent / "fixtures"
NOW = dt.datetime(2026, 12, 10, 17, 30, tzinfo=TZ)


def raw(name):
    return gzip.decompress((FIX / (name + ".gz")).read_bytes())


class FakeResponse:
    def __init__(self, content, url):
        self.content, self.url, self.text = content, url, content.decode("utf-8", "ignore")


def fake_get(name, url):
    return mock.patch.object(sources, "get", return_value=FakeResponse(raw(name), url))


class Places(unittest.TestCase):
    def test_city_and_district(self):
        self.assertEqual(config.place_of("Großeinsatz in Bayreuther Königsallee"), "Bayreuth")
        self.assertEqual(config.place_of("Unfall bei Pegnitz: zwei Verletzte"), "Pegnitz")
        self.assertEqual(config.place_of("Kreisstraße BT 30 bei Hetzendorf im Landkreis Bayreuth saniert"),
                         "Landkreis Bayreuth")

    def test_not_ours(self):
        self.assertEqual(config.place_of("Unfall in der Bayreuther Straße in Nürnberg"), "")
        self.assertEqual(config.place_of("Coca-Cola-Truck in Bayern: In welchen Städten er hält"), "")
        self.assertEqual(config.place_of("Haag an der Amper: Feuerwehr im Einsatz"), "")
        self.assertEqual(config.place_of("Haag: Brand in Scheune", local_source=True), "Haag")


class Sources(unittest.TestCase):
    def test_google_news(self):
        with fake_get("gnews_bt_1d", "x"):
            rows = sources.gnews_leads("Bayreuth")
        self.assertGreater(len(rows), 20)
        titles = [r["title"] for r in rows]
        self.assertIn("Großeinsatz in Bayreuther Königsallee", titles)
        r = next(r for r in rows if r["title"] == "Großeinsatz in Bayreuther Königsallee")
        self.assertEqual(r["publisher"], "Radio Mainwelle")
        self.assertTrue(r["published"].startswith("2026-12-10"))

    def test_police_rss(self):
        with fake_get("pol_ofr_rss", "x"):
            rows = sources.rss_leads("Polizei Oberfranken", "x", "police", True)
        self.assertGreater(len(rows), 10)
        self.assertTrue(all(r["url"].startswith("https://") for r in rows))

    def test_html_lists(self):
        cases = {"lk_home": "https://www.landkreis-bayreuth.de/",
                 "stw_fahrplan": "https://www.stadtwerke-bayreuth.de/bus-parken/fahrplanaenderungen",
                 "stbabt": "https://www.stbabt.bayern.de/service/medien/pressemitteilungen/index.php",
                 "kfv": "https://www.kfv-bayreuth.de/aktuelles/einsaetze/",
                 "infr_lk": "https://www.infranken.de/lk/bayreuth/",
                 "br24_ofr": "https://www.br.de/nachrichten/oberfranken"}
        for name, url in cases.items():
            src = next(s for s in config.HTML_SOURCES if s[1] == url)
            with fake_get(name, url):
                rows = sources.html_leads(src[0], url, src[2], src[3], src[4])
            self.assertGreaterEqual(len(rows), 3, name)
            dated = [r for r in rows if r["published"]]
            if name in ("lk_home", "stw_fahrplan"):
                self.assertGreaterEqual(len(dated), 3, name)


class Triage(unittest.TestCase):
    def setUp(self):
        self.state = store.empty()
        self.stats = store.Stats(self.state)

    def lead(self, title, kind="gnews", hours=1, publisher="X", geo=True):
        when = dt.datetime.now(TZ) - dt.timedelta(hours=hours)
        return sources.lead("Google News" if kind == "gnews" else "Src", kind,
                            "https://example.org/" + str(abs(hash(title))), title, "", when, geo,
                            publisher=publisher, channel="test")

    def test_same_story_two_outlets_is_one_event(self):
        leads = [self.lead("Großeinsatz in Bayreuther Königsallee", publisher="Radio Mainwelle"),
                 self.lead("Großeinsatz in der Königsallee in Bayreuth: Polizei sperrt Straße", publisher="Tagblatt")]
        clusters = events.triage(leads, self.state, self.stats)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(len(clusters[0]["leads"]), 2)
        self.assertEqual(clusters[0]["importance"], "major")

    def test_seen_old_foreign_filtered(self):
        leads = [self.lead("Galeria Bayreuth steht vor dem Aus"),
                 self.lead("Coca-Cola-Truck in Bayern: In welchen Städten er hält"),
                 self.lead("Alte Meldung aus Bayreuth", hours=100)]
        clusters = events.triage(leads, self.state, self.stats)
        self.assertEqual([c["leads"][0]["title"] for c in clusters], ["Galeria Bayreuth steht vor dem Aus"])
        again = events.triage(leads, self.state, self.stats)
        self.assertEqual(again, [])

    def test_duplicate_of_recent_event(self):
        self.state["events"].append({"id": "e1", "ts": dt.datetime.now().timestamp(),
                                     "tokens": sorted(events.tokens("A9 bei Bayreuth: Eisglätte erzwingt Vollsperrung")),
                                     "title_ru": "A9 перекрыта"})
        clusters = events.triage([self.lead("Eisglätte erzwingt Vollsperrung der A9 bei Bayreuth")], self.state, self.stats)
        self.assertEqual(clusters, [])

    def test_urgent_rules(self):
        self.assertEqual(events.rule_importance("Fliegerbombe in Bayreuth gefunden – Evakuierung"), "urgent")
        self.assertEqual(events.rule_importance("Vollsperrung der B85 bei Creußen"), "major")
        self.assertEqual(events.rule_importance("Weihnachtsmarkt öffnet"), "normal")

    def test_first_run_is_limited(self):
        leads = [self.lead("Galeria Bayreuth steht vor dem Aus", hours=20),
                 self.lead("Stromausfall in Bindlach", hours=2)]
        clusters = events.triage(leads, self.state, self.stats, fresh_start_hours=10)
        self.assertEqual(len(clusters), 1)


class Posts(unittest.TestCase):
    item = {"title": "Закрытие термы в Обернзее на два дня из-за работ", "category": "utilities",
            "importance": "normal", "place": "район Байройт",
            "paragraphs": ["Терма Обернзее будет закрыта **14 и 15 декабря**. Причина — ремонт электрощитовой.",
                           "С **16 декабря** терма снова работает в обычном режиме."]}

    def test_format(self):
        text = post.compose(self.item, "Landkreis Bayreuth", "https://www.landkreis-bayreuth.de/x",
                            dt.datetime(2026, 12, 10, 9, 0, tzinfo=TZ))
        self.assertTrue(text.startswith("🔧 <b>Закрытие термы"))
        self.assertIn("📍 район Байройт", text)
        self.assertIn("<b>14 и 15 декабря</b>", text)
        self.assertRegex(text, r'Источник \(10\.12(\.2026)?\): <a href="https://www.landkreis-bayreuth.de/x">Landkreis Bayreuth</a>')
        self.assertTrue(text.endswith("#Байройт24 #КоммунальныеУслуги"))

    def test_caption_never_too_long(self):
        long = dict(self.item, paragraphs=["Очень длинный абзац. " * 60, "Второй. " * 50, "Третий. " * 50])
        text = post.compose(long, "Src", "https://x.de/a", None)
        self.assertLessEqual(post.visible(text), post.CAPTION_LIMIT)
        self.assertIn("#Байройт24", text)

    def test_card_png(self):
        png = post.card(self.item)
        self.assertTrue(png.startswith(b"\x89PNG"))
        from PIL import Image
        import io
        self.assertEqual(Image.open(io.BytesIO(png)).size, (1000, 500))

    def test_map_only_for_real_address(self):
        self.assertTrue(post.map_url("Königsallee", "Байройт", "Einsatz in der Königsallee"))
        self.assertEqual(post.map_url("Hauptstraße 5", "Байройт", "Einsatz in der Königsallee"), "")
        self.assertEqual(post.map_url("", "Байройт", "x"), "")

    def test_address_becomes_map_link(self):
        item = dict(self.item, paragraphs=["Сбор у входа, Gerberplatz 1, в **18:00**."])
        maps = post.map_url("Gerberplatz 1", "Bayreuth", "Treffpunkt Gerberplatz 1")
        text = post.compose(item, "Src", "https://x.de/a", None, address="Gerberplatz 1", maps=maps)
        self.assertIn('<a href="https://www.google.com/maps/search/?api=1&amp;query=Gerberplatz+1%2C+Bayreuth">Gerberplatz 1</a>', text)
        self.assertIn("📍 район Байройт\n", text)
        # Адреса нет в тексте поста — ссылкой становится строка места.
        text = post.compose(self.item, "Src", "https://x.de/a", None, address="Königsallee 12", maps=maps)
        self.assertIn('📍 район Байройт, <a href="https://www.google.com/maps/', text)
        self.assertIn(">Königsallee 12</a>", text)
        # Без подтверждённого адреса ссылок нет.
        text = post.compose(self.item, "Src", "https://x.de/a", None, address="Königsallee", maps="")
        self.assertNotIn("google.com/maps", text)

    def test_unverified_numbers(self):
        item = dict(self.item, paragraphs=["Пострадали 5 человек, ущерб 30 000 евро, **14 декабря**."])
        odd = post.unverified_numbers(item, "Zwei Verletzte am 14. Dezember, Schaden 30.000 Euro",
                                      dt.datetime(2026, 12, 10, tzinfo=TZ))
        self.assertEqual(odd, ["5"])


if __name__ == "__main__":
    unittest.main()


class FakeTG:
    def __init__(self):
        self.drafts, self.notes = [], []

    def draft(self, did, text, png, buttons, approve=True):
        self.drafts.append((did, text, buttons, approve))
        return {"message_id": len(self.drafts)}

    def note(self, text, reply_to=None, buttons=None):
        self.notes.append(text)
        return {"message_id": 100 + len(self.notes)}


class Pipeline(unittest.TestCase):
    def test_news_run_end_to_end(self):
        from bot import run
        state = store.empty()
        state["flags"]["started"] = "x"
        stats = store.Stats(state)
        when = dt.datetime.now(TZ) - dt.timedelta(hours=1)
        leads = [sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/AAA",
                              "Großeinsatz in Bayreuther Königsallee", "", when, True,
                              publisher="Radio Mainwelle", channel="g"),
                 sources.lead("Polizei Oberfranken", "police", "https://www.polizei.bayern.de/a/1",
                              "Weihnachtsfeier im Kindergarten", "Bayreuth. Kleine Feier.", when, True, channel="p")]
        art = {"url": "https://www.mainwelle.de/x", "text": "Am Donnerstag kam es in der Königsallee zu einem "
               "Zugunfall. Die Straße war gesperrt. " * 5, "published": when, "paywall": False, "host": "mainwelle.de"}

        class Ed:
            used = "fake"

            def describe(self):
                return "fake"

            def verify(self, items):
                return {it["id"]: {"ok": True, "fixes": []} for it in items}

            def edit(self, items, ctx):
                out = {}
                for it in items:
                    if "Königsallee" in it["title_de"]:
                        out[it["id"]] = {"decision": "publish", "newsworthiness": 4, "importance": "normal",
                                         "category": "police", "place": "Байройт", "address": "Königsallee",
                                         "title": "Крупная операция на Königsallee",
                                         "paragraphs": ["В четверг на Königsallee произошёл наезд поезда. Улица была перекрыта."]}
                    else:
                        out[it["id"]] = {"decision": "publish", "newsworthiness": 2, "importance": "normal",
                                         "category": "city", "title": "Праздник", "paragraphs": ["Праздник."]}
                return out

        tg = FakeTG()
        with mock.patch.object(sources, "collect", return_value=leads), \
                mock.patch("bot.article.original", return_value=art), \
                mock.patch.object(run, "Editor", Ed):
            run.run_news(tg, state, stats, dry=False)
        self.assertEqual(len(tg.drafts), 1)
        did, text, buttons, approve = tg.drafts[0]
        self.assertIn("Крупная операция", text)
        self.assertTrue(text.startswith("🚓 <b>Крупная операция"))
        self.assertEqual(buttons[0][0]["url"], "https://www.mainwelle.de/x")
        self.assertEqual(buttons[0][1]["text"], "📍 На карте")
        # ИИ поставил normal, правила нашли «Großeinsatz» → важно.
        proposed = [e for e in state["events"] if e["status"] == "proposed"]
        self.assertEqual(proposed[0]["importance"], "major")
        self.assertEqual(stats.data["skipped"][-1]["reason"], "второстепенное")
        run.report(tg, state, [])
        self.assertIn("Отчёт редакции", tg.notes[-1])

    def test_ai_down_goes_to_queue(self):
        from bot import run
        from bot.ai import Unavailable
        state = store.empty()
        state["flags"]["started"] = "x"
        stats = store.Stats(state)
        when = dt.datetime.now(TZ) - dt.timedelta(hours=1)
        leads = [sources.lead("Stadt Bayreuth", "official", "https://www.bayreuth.de/fliegerbombe",
                              "Fliegerbombe in Bayreuth: Evakuierung", "", when, False, channel="s")]

        class Down:
            used = ""

            def describe(self):
                return "down"

            def edit(self, items, ctx):
                raise Unavailable("503")

        tg = FakeTG()
        art = {"url": leads[0]["url"], "text": "", "published": None, "paywall": True, "host": ""}
        with mock.patch.object(sources, "collect", return_value=leads), \
                mock.patch("bot.article.original", return_value=art), mock.patch.object(run, "Editor", Down):
            run.run_news(tg, state, stats, dry=False)
        self.assertEqual(len(state["queue"]), 1)
        self.assertIn("Важный сигнал", tg.notes[0])
        # Следующий запуск берёт из очереди, повторный сырой сигнал не шлёт.
        with mock.patch.object(sources, "collect", return_value=[]), \
                mock.patch("bot.article.original", return_value=art), mock.patch.object(run, "Editor", Down):
            run.run_news(tg, state, stats, dry=False)
        self.assertEqual(len(tg.notes), 1)
        self.assertEqual(len(state["queue"]), 1)


class Guards(unittest.TestCase):
    def test_police_place_from_text_and_old_articles(self):
        from bot import run
        state = store.empty()
        state["flags"]["started"] = "x"
        stats = store.Stats(state)
        when = dt.datetime.now(TZ) - dt.timedelta(hours=2)
        leads = [sources.lead("Polizei Oberfranken", "police", "https://www.polizei.bayern.de/1",
                              "Unbekannte stehlen Baumaschinen", "", when, True, channel="p"),
                 sources.lead("Polizei Oberfranken", "police", "https://www.polizei.bayern.de/2",
                              "Einbruch in Einfamilienhaus", "", when, True, channel="p"),
                 sources.lead("Stadt Pegnitz", "official", "https://www.pegnitz.de/aktuelles/x",
                              "Weihnachtsmarkt Pegnitz startet am Wochenende", "", None, False, channel="s")]
        texts = {"https://www.polizei.bayern.de/1": ("BAYREUTH. Von einer Baustelle in der Bernecker Straße ...", when),
                 "https://www.polizei.bayern.de/2": ("HOF. Unbekannte brachen ein ...", when),
                 "https://www.pegnitz.de/aktuelles/x": ("Der Markt ...", dt.datetime(2025, 12, 1, tzinfo=TZ))}
        seen_items = []

        class Ed:
            used = "fake"

            def describe(self):
                return "fake"

            def verify(self, items):
                return {it["id"]: {"ok": True, "fixes": []} for it in items}

            def edit(self, items, ctx):
                seen_items.extend(items)
                return {it["id"]: {"decision": "skip", "skip_reason": "тест"} for it in items}

        def fake_original(row):
            text, pub = texts[row["url"]]
            return {"url": row["url"], "text": text, "published": pub, "paywall": False, "host": "x"}

        with mock.patch.object(sources, "collect", return_value=leads), \
                mock.patch("bot.article.original", side_effect=fake_original), mock.patch.object(run, "Editor", Ed):
            run.run_news(FakeTG(), state, stats, dry=False)
        self.assertEqual([i["title_de"] for i in seen_items], ["Unbekannte stehlen Baumaschinen"])

    def test_death_guard_and_rules(self):
        item = {"title": "Поезд сбил человека", "paragraphs": ["Пострадавший скончался на месте."]}
        self.assertTrue(post.unsupported_death(item, "Zugunfall mit Personenschaden in Bayreuth"))
        self.assertFalse(post.unsupported_death(item, "Ein Mann kam ums Leben"))
        self.assertEqual(events.rule_importance("Feuerwehr lädt zum Tag der offenen Tür"), "normal")
        self.assertEqual(events.rule_importance("Schließlich gibt es Glühwein"), "normal")
        self.assertEqual(events.rule_importance("Dachstuhlbrand in Pegnitz"), "major")


class Buttons(unittest.TestCase):
    def test_publish_button_copies_draft_to_channel(self):
        import tempfile
        from bot import tg as tgmod
        calls = []

        class R:
            def __init__(self, result):
                self.status_code, self.headers, self._r = 200, {"content-type": "application/json"}, result

            def json(self):
                return {"ok": True, "result": self._r}

        msg = {"chat": {"id": 42}, "message_id": 5, "caption": "🚧 Заголовок",
               "reply_markup": {"inline_keyboard": [[{"text": "✅ В канал", "callback_data": "pub:abc"}],
                                                    [{"text": "Первоисточник", "url": "https://x.de"}]]}}

        def fake_post(url, json=None, data=None, files=None, timeout=None):
            method = url.rsplit("/", 1)[-1]
            self.assertGreater(timeout[1], 0)
            calls.append((method, json))
            if method == "getWebhookInfo":
                return R({"url": ""})
            if method == "getUpdates":
                return R([{"update_id": 7, "callback_query": {"id": "q", "from": {"id": 42}, "data": "pub:abc", "message": msg}}])
            if method == "copyMessage":
                return R({"message_id": 99})
            return R(True)

        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t", "ADMIN_CHAT_ID": "42"}), \
                mock.patch.object(tgmod, "PUBLISHED", pathlib.Path(d) / "published.json"), \
                mock.patch.object(tgmod.requests, "post", side_effect=fake_post):
            bot = tgmod.Telegram()
            self.assertEqual(bot.process_buttons(), 1)
            copy = next(p for m, p in calls if m == "copyMessage")
            self.assertEqual(copy["reply_markup"]["inline_keyboard"], [[{"text": "Первоисточник", "url": "https://x.de"}]])
            self.assertEqual(tgmod.load_published()[0]["link"], "https://t.me/Bayreuth24/99")
            self.assertEqual(bot._offset(), 8)
            calls.clear()
            bot.handle({"id": "q2", "from": {"id": 42}, "data": "pub:abc", "message": msg})
            self.assertNotIn("copyMessage", [m for m, _ in calls])


class Stories(unittest.TestCase):
    def run_update(self, prev_published):
        from bot import run
        state = store.empty()
        state["flags"]["started"] = "x"
        old = time_ago(days=4)
        state["events"].append({"id": "gal1", "ts": old, "status": "proposed", "title_ru": "Galeria под угрозой",
                                "title_de": "Galeria Bayreuth vor dem Aus", "tokens": ["galeria", "dem"],
                                "story_tag": "GaleriaBayreuth", "track": True})
        published = [{"id": "gal1", "title": "🏛 Galeria под угрозой", "link": "https://t.me/Bayreuth24/40", "ts": old}] \
            if prev_published else []
        stats = store.Stats(state)
        when = dt.datetime.now(TZ) - dt.timedelta(hours=1)
        leads = [sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/G2",
                              "Galeria Bayreuth: Schließung zum 31. Januar besiegelt", "", when, True,
                              publisher="Kurier", channel="g")]
        art = {"url": "https://www.kurier.de/g2", "text": "Die Galeria-Filiale in Bayreuth schließt am 31. Januar. " * 6,
               "published": when, "paywall": False, "host": "kurier.de"}
        seen_ctx = {}

        class Ed:
            used = "fake"

            def describe(self):
                return "fake"

            def verify(self, items):
                return {it["id"]: {"ok": True, "fixes": []} for it in items}

            def edit(self, items, ctx):
                seen_ctx.update(ctx)
                return {it["id"]: {"decision": "publish", "is_update": True, "duplicate_of": "gal1",
                                   "newsworthiness": 4, "importance": "major", "category": "city",
                                   "place": "Байройт", "title": "Galeria в Байройте закроется 31 января",
                                   "paragraphs": ["Филиал закроется **31 января**."], "track": True,
                                   "story_tag": "Galeria"} for it in items}

        tg = FakeTG()
        with mock.patch("bot.run.load_published", return_value=published), \
                mock.patch.object(sources, "collect", return_value=leads), \
                mock.patch("bot.article.original", return_value=art), mock.patch.object(run, "Editor", Ed):
            run.sync_archive(state)
            run.run_news(tg, state, stats, dry=False)
        return tg, seen_ctx

    def test_update_links_previous_post_and_keeps_story_tag(self):
        tg, ctx = self.run_update(prev_published=True)
        text = tg.drafts[0][1]
        self.assertTrue(text.startswith("🔄 <b>Обновление.</b>"))
        self.assertIn('⬅️ <a href="https://t.me/Bayreuth24/40">Предыдущая новость по теме</a>', text)
        self.assertTrue(text.endswith("#Байройт24 #Город #GaleriaBayreuth"))
        self.assertTrue(any(x.get("published") and x["id"] == "gal1" for x in ctx["possible_duplicates_all"]))

    def test_update_of_unpublished_story_is_plain_news(self):
        tg, _ = self.run_update(prev_published=False)
        text = tg.drafts[0][1]
        self.assertFalse(text.startswith("🔄"))
        self.assertNotIn("Предыдущая новость", text)
        self.assertIn("#Galeria", text)


def time_ago(days):
    return dt.datetime.now().timestamp() - days * 86400


class Rubrics(unittest.TestCase):
    def rows(self):
        import json
        return json.loads(raw("events_weekend"))["values"]

    def test_afisha_filters_courses_and_cancelled(self):
        from bot import extras
        titles = [e["title"] for e in extras.candidates(self.rows())]
        self.assertIn("Krampus und Hexenlauf", titles)
        self.assertFalse(any("ENTFÄLLT" in t or "Kursstart" in t or "Fitnesskurs" in t for t in titles))
        self.assertEqual(len(titles), len(set(titles)))

    def test_afisha_post_with_and_without_ai(self):
        import json
        from bot import extras
        from bot.ai import Unavailable

        class Down:
            def raw(self, *_):
                raise Unavailable("503")

        start, end = dt.date(2026, 12, 11), dt.date(2026, 12, 13)
        text, png = extras.afisha_post(self.rows(), start, end, editor=Down())
        self.assertIn("Афиша выходных: 11–13 декабря", text)
        self.assertIn("<b>Пятница, 11 декабря</b>", text)
        self.assertIn("region-bayreuth.de/veranstaltung/", text)
        self.assertLessEqual(post.visible(text), post.CAPTION_LIMIT)
        self.assertTrue(png.startswith(b"\x89PNG"))
        ev = extras.candidates(self.rows())
        krampus = next(e for e in ev if e["title"] == "Krampus und Hexenlauf")

        class Ed:
            def raw(self, *_):
                return json.dumps({"items": [{"id": krampus["id"], "title_ru": "Шествие крампусов и ведьм",
                                              "note": "зимнее шествие"}] * 1 + [{"id": e["id"], "title_ru": e["title"], "note": ""} for e in ev[:3]]})

        text, _ = extras.afisha_post(self.rows(), start, end, editor=Ed())
        self.assertIn(">Шествие крампусов и ведьм</a> (зимнее шествие, Stadtparkett Bayreuth) · бесплатно", text)

    def test_fuel_post(self):
        from bot import extras
        st = [{"brand": b, "street": "Nürnberger Str.", "houseNumber": str(i), "postCode": 95448, "place": "Bayreuth",
               "isOpen": True, "e5": 1.8 - i / 100, "e10": 1.74 - i / 100, "diesel": 1.66 - i / 100, "dist": i}
              for i, b in enumerate(["ARAL", "JET", "Shell", "Total"])]
        text, png = extras.fuel_post(st, now=dt.datetime(2026, 12, 11, 17, 5, tzinfo=TZ))
        self.assertIn("цены на 17:05", text)
        self.assertIn("1,630 € — Total", text)
        self.assertIn("google.com/maps", text)
        self.assertLessEqual(post.visible(text), post.CAPTION_LIMIT)
        self.assertIsNone(extras.fuel_post(st[:2])[0])


class AlertsRu(unittest.TestCase):
    alert = {"headline": "Hochwasserwarnung vor Ausuferungen und Überschwemmungen", "severity": "minor",
             "url": "https://warnung.bund.de/meldungen/x", "source": "Wasserwirtschaftsamt Weiden",
             "description": "Es kommt zu Ausuferungen am Roten Main.", "instruction": "Meiden Sie Ufer.",
             "areas": ["Landkreis Bayreuth"]}

    def test_without_ai_title_is_russian(self):
        from bot import alerts_ru
        from bot.ai import Unavailable

        class Down:
            def raw(self, *_):
                raise Unavailable("x")

        text, title = alerts_ru.render([self.alert], editor=Down(),
                                       severity={"minor": ("Информация об опасности", 3)})
        self.assertEqual(title, "Угроза паводка: Возможны подтопления")
        self.assertTrue(text.startswith("⚠️ <b>Угроза паводка"))
        self.assertIn("Оригинал: <i>Hochwasserwarnung", text)

    def test_with_ai(self):
        import json
        from bot import alerts_ru

        class Ed:
            def raw(self, *_):
                return json.dumps({"title": "Угроза паводка: возможны подтопления",
                                   "what": "Реки могут выйти из берегов, в том числе Roter Main.",
                                   "advice": ["Держитесь подальше от берегов"]})

        text, title = alerts_ru.render([self.alert], editor=Ed(), severity={"minor": ("Информация об опасности", 3)},
                                       region_text=lambda a: "район Байройт", short_period=lambda a: "до 11.12, 21:00")
        self.assertIn("<b>Что делать:</b>\n• Держитесь подальше от берегов", text)
        self.assertIn('🟡 Информация об опасности · 📍 <a href="https://warnung.bund.de/meldungen/x">район Байройт</a>', text)
        self.assertLessEqual(post.visible(text), post.CAPTION_LIMIT)


class Weather(unittest.TestCase):
    def test_headline_range_matches_daytime(self):
        from bot.weather import render_forecast
        day = "2026-12-11"
        temps = [7, 7, 6, 5, 4, 3, 2, 1, 1, 1, 2, 2, 3, 3, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1]
        hourly = {"time": [f"{day}T{h:02d}:00" for h in range(24)], "temperature_2m": temps,
                  "apparent_temperature": temps, "precipitation_probability": [10] * 24, "wind_gusts_10m": [20] * 24}
        daily = {"time": [day], "temperature_2m_min": [1], "temperature_2m_max": [7], "weather_code": [80]}
        data = {"latitude": 49.95, "longitude": 11.58, "timezone": "Europe/Berlin", "hourly": hourly, "daily": daily}
        text = render_forecast(data, dt.datetime(2026, 12, 11, 6, 30, tzinfo=TZ))
        self.assertIn("Временами небольшой дождь. <b>+1°…+3°C</b>", text)
        self.assertIn("Ночью до +7°C, днём прохладнее.", text)


class Editorial(unittest.TestCase):
    def test_current_year_removed(self):
        item = {"title": "Терма закрыта 14 декабря 2026 года", "category": "city", "importance": "normal",
                "place": "Байройт", "paragraphs": ["С 1 января 2027 года и до 15 декабря 2026 г. всё."]}
        year = dt.datetime.now(TZ).year
        text = post.compose(dict(item, title=f"Терма закрыта 14 декабря {year} года",
                                 paragraphs=[f"До 15 декабря {year} г. и с 1 января {year + 1} года."]), "S", "https://x.de", None)
        self.assertIn("Терма закрыта 14 декабря</b>", text)
        self.assertIn(f"До 15 декабря и с 1 января {year + 1} года.", text)

    def test_closure_not_major_by_rules(self):
        self.assertEqual(events.rule_importance("Amt für Ernährung am 15. Dezember geschlossen"), "normal")
        self.assertEqual(events.rule_importance("Galeria Bayreuth vor dem Aus"), "major")


class AiGuards(unittest.TestCase):
    def test_foreign_letters_rejected_and_retried(self):
        import json
        from bot import ai
        ed = ai.Editor()
        ed.gemini_key, ed.gemini_models, ed.router_key, ed.router_models = "k", ["m1", "m2"], "", []
        answers = iter([json.dumps({"items": [{"id": "c0", "title": "уберите автомобиل"}]}),
                        json.dumps({"items": [{"id": "c0", "title": "уберите автомобиль"}]})])
        with mock.patch.object(ed, "_gemini", side_effect=lambda *a, **k: next(answers)):
            out = ed.edit([{"id": "c0"}], {})
        self.assertEqual(out["c0"]["title"], "уберите автомобиль")
        self.assertEqual(ai.foreign_chars("Königsallee, Café, Gemeinsam"), [])


class Translit(unittest.TestCase):
    def test_translit_detected(self):
        from bot.ai import translit
        self.assertTrue(translit("Ugroza pavodka: vozmozhny podtopleniya na reke Main u Mainleus"))
        self.assertFalse(translit("Угроза паводка: уровень воды на реке Haidenaab у Pressath растёт"))
        self.assertFalse(translit("Уберите автомобили из опасных зон"))

    def test_alert_translit_goes_to_next_model(self):
        import json
        from bot import ai, alerts_ru
        ed = ai.Editor()
        ed.gemini_key, ed.gemini_models, ed.router_key, ed.router_models = "k", ["m1", "m2"], "", []
        bad = json.dumps({"title": "Ugroza pavodka: vozmozhny podtopleniya", "what": "V sosednem rayone Kulmbach", "advice": []})
        good = json.dumps({"title": "Угроза паводка", "what": "В соседнем районе Кульмбах растёт уровень воды", "advice": []})
        answers = iter([bad, bad, good])
        with mock.patch.object(ed, "_gemini", side_effect=lambda *a, **k: next(answers)):
            ru = alerts_ru.russian({"headline": "Hochwasserwarnung"}, ed)
        self.assertEqual(ru["title"], "Угроза паводка")
        self.assertTrue(ru["ai"])


class Proofread(unittest.TestCase):
    def test_corrector_fixes_place_and_notes_it(self):
        from bot import run

        class Ed:
            def verify(self, items):
                return {"c0": {"ok": False, "title": "Свидетели в Нойенмаркте", "place": "Нойенмаркт (район Кульмбах)",
                               "paragraphs": ["В Нойенмаркте…"], "fixes": ["Ноймаркт → Нойенмаркт"]}}
        results = {"c0": {"decision": "publish", "title": "Свидетели в Ноймаркте", "place": "Ноймаркт",
                          "paragraphs": ["В Ноймаркт-ин-дер-Оберпфальц…"]},
                   "c1": {"decision": "skip"}}
        chunk = [("c0", {}, {"title": "Zeugen in Neuenmarkt"}, {"text": "Neuenmarkt"}), ("c1", {}, {"title": "x"}, {"text": ""})]
        run.proofread(Ed(), chunk, results)
        self.assertEqual(results["c0"]["place"], "Нойенмаркт (район Кульмбах)")
        self.assertEqual(results["c0"]["_fixes"], ["Ноймаркт → Нойенмаркт"])

    def test_corrector_down_marks_unchecked(self):
        from bot import run

        class Ed:
            def verify(self, items):
                raise RuntimeError("503")
        results = {"c0": {"decision": "publish", "title": "T", "paragraphs": ["p"]}}
        run.proofread(Ed(), [("c0", {}, {"title": "x"}, {"text": "y"})], results)
        self.assertTrue(results["c0"]["_unchecked"])


BREW_TITLE = "Erstes Bayreuther Hell wird im neuen Brauhaus abgefüllt"
BREW_BODY = ("Die Testphase ist abgeschlossen, die Produktion läuft bereits: Am Mittwoch (16. Dezember) wird das erste "
             "Bayreuther Hell im neuen Bayreuther Brauhaus in Oberobsang abgefüllt. Dann rollen die ersten Flaschen "
             "vom Band. Künftig wird die Brauerei das Bayreuther Hell ausschließlich am neuen Standort produzieren, "
             "als einzige Biersorte. Bei voller Auslastung kann die Anlage bis zu 40.000 Flaschen pro Stunde abfüllen, "
             "aufs Jahr gerechnet sind das bis zu 500.000 Hektoliter.")
BREW_TEASER = "Die Testphase ist abgeschlossen, die Produktion läuft bereits."


def app_page(head="", body='<div id="app"></div><script src="/app.js"></script>'):
    """Страница сайта-приложения: в HTML только шапка, текст рисует скрипт."""
    return (f'<html><head><title>{BREW_TITLE} | Radio Mainwelle</title>'
            f'<meta property="og:title" content="{BREW_TITLE}">'
            f'<meta property="og:description" content="{BREW_TEASER}">{head}</head>'
            f'<body>{body}</body></html>').encode()


class ArticleText(unittest.TestCase):
    URL = "https://www.mainwelle.de/brauhaus"

    def fetch(self, pages):
        from bot import article
        # Без trafilatura: проверяем запасные способы одинаково локально и на GitHub.
        with mock.patch.object(article, "get", side_effect=lambda url, **k: FakeResponse(pages[url], url)), \
                mock.patch.object(article, "trafilatura", None):
            return article.fetch(self.URL)

    def test_json_ld_article_body_and_teaser(self):
        import json
        ld = {"@context": "https://schema.org", "@graph": [
            {"@type": "WebSite", "name": "Radio Mainwelle"},
            {"@type": "NewsArticle", "headline": BREW_TITLE, "datePublished": "2026-12-14T05:08:00+01:00",
             "articleBody": "<p>" + BREW_BODY.replace(" Dann", "</p><p>Dann") + "</p>"}]}
        art = self.fetch({self.URL: app_page(f'<script type="application/ld+json">{json.dumps(ld)}</script>')})
        self.assertIn("Oberobsang", art["text"])
        self.assertIn("40.000 Flaschen", art["text"])
        self.assertNotIn("<p>", art["text"])
        self.assertFalse(art["paywall"])
        self.assertEqual(art["teaser"], BREW_TEASER)
        self.assertEqual(art["published"].date(), dt.date(2026, 12, 14))

    def test_text_from_app_json_skips_unrelated_long_strings(self):
        import json
        cookies = "Wir verwenden Cookies und ähnliche Technologien auf dieser Webseite, um Ihnen ein optimales Erlebnis zu bieten. " * 6
        data = {"props": {"consent": cookies, "article": {"title": BREW_TITLE, "content": "<p>" + BREW_BODY + "</p>"},
                          "more": [{"teaser": "Kurz notiert."}]}}
        script = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
        art = self.fetch({self.URL: app_page(body='<div id="__next"></div>' + script)})
        self.assertIn("Oberobsang", art["text"])
        self.assertIn("ausschließlich", art["text"])  # ß из JSON раскодирован
        self.assertNotIn("Cookies", art["text"])

    def test_amp_version_when_page_is_empty(self):
        amp = self.URL + "/amp"
        art = self.fetch({self.URL: app_page('<link rel="amphtml" href="/brauhaus/amp">'),
                          amp: f"<html><body><article><p>{BREW_BODY}</p></article></body></html>".encode()})
        self.assertIn("Oberobsang", art["text"])

    def test_paid_article_body_not_taken(self):
        import json
        ld = {"@type": "NewsArticle", "isAccessibleForFree": False, "articleBody": BREW_BODY}
        art = self.fetch({self.URL: app_page(f'<script type="application/ld+json">{json.dumps(ld)}</script>')})
        self.assertEqual(art["text"], "")
        self.assertTrue(art["paywall"])
        self.assertEqual(art["teaser"], BREW_TEASER)


class HeadlineOnly(unittest.TestCase):
    def test_teaser_goes_to_ai_and_guesswork_is_cut(self):
        from bot import run
        state = store.empty()
        state["flags"]["started"] = "x"
        stats = store.Stats(state)
        when = dt.datetime.now(TZ) - dt.timedelta(hours=1)
        leads = [sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/BBB", BREW_TITLE, "",
                              when, True, publisher="Radio Mainwelle", channel="g")]
        art = {"url": "https://www.mainwelle.de/brauhaus", "text": "", "teaser": BREW_TEASER, "published": when,
               "paywall": True, "host": "mainwelle.de"}
        seen = {}

        class Ed:
            used = "fake"

            def describe(self):
                return "fake"

            def verify(self, items):
                seen["verify"] = items
                return {it["id"]: {"ok": True, "fixes": []} for it in items}

            def edit(self, items, ctx):
                seen["edit"] = items
                return {it["id"]: {"decision": "publish", "newsworthiness": 3, "importance": "normal",
                                   "category": "city", "place": "Байройт",
                                   "title": "На новой пивоварне в Байройте разольют первое Bayreuther Hell",
                                   "paragraphs": ["Пробный запуск завершён, производство уже идёт.",
                                                  "Пивоварня начинает полноценную работу в городе."]}
                        for it in items}

        tg = FakeTG()
        with mock.patch.object(sources, "collect", return_value=leads), \
                mock.patch("bot.article.original", return_value=art), \
                mock.patch.object(run, "Editor", Ed):
            run.run_news(tg, state, stats, dry=False)
        self.assertEqual(seen["edit"][0]["summary_de"], BREW_TEASER)
        self.assertFalse(seen["edit"][0]["has_text"])
        self.assertFalse(seen["verify"][0]["has_text"])
        self.assertEqual(seen["verify"][0]["text_de"], BREW_TEASER)
        self.assertEqual(len(tg.drafts), 1)
        text = tg.drafts[0][1]
        self.assertIn("Пробный запуск завершён", text)
        self.assertNotIn("полноценную работу", text)
        self.assertIn("только по заголовку и анонсу", tg.notes[0])


class SmallTowns(unittest.TestCase):
    """Обычные новости общин района — только при оценке 4+, происшествия и важное — как раньше."""

    def run_one(self, title, category, place, worth, importance="normal"):
        from bot import run
        state = store.empty()
        state["flags"]["started"] = "x"
        stats = store.Stats(state)
        when = dt.datetime.now(TZ) - dt.timedelta(hours=1)
        leads = [sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/S" + str(abs(hash(title))),
                              title, "", when, True, publisher="Nordbayerischer Kurier", channel="g")]
        art = {"url": "https://www.kurier.de/x" + str(abs(hash(title))), "text": BREW_BODY, "teaser": "",
               "published": when, "paywall": False, "host": "kurier.de"}

        class Ed:
            used = "fake"

            def describe(self):
                return "fake"

            def verify(self, items):
                return {it["id"]: {"ok": True, "fixes": []} for it in items}

            def edit(self, items, ctx):
                return {it["id"]: {"decision": "publish", "newsworthiness": worth, "importance": importance,
                                   "category": category, "place": place, "title": "Заголовок новости",
                                   "paragraphs": ["Текст новости."]} for it in items}

        tg = FakeTG()
        with mock.patch.object(sources, "collect", return_value=leads), \
                mock.patch("bot.article.original", return_value=art), mock.patch.object(run, "Editor", Ed):
            run.run_news(tg, state, stats, dry=False)
        skipped = [s["reason"] for day in state["stats"].values() for s in day.get("skipped", [])]
        return len(tg.drafts), skipped

    def test_routine_commune_news_skipped(self):
        drafts, skipped = self.run_one("Pottenstein: Vier neue Feldgeschworene vereidigt", "district", "Поттенштайн", 3)
        self.assertEqual(drafts, 0)
        self.assertIn("мелкая новость общины", skipped)

    def test_commune_news_rated_important_passes(self):
        self.assertEqual(self.run_one("Pottenstein: Neuer Kindergarten öffnet", "schools", "Поттенштайн", 4)[0], 1)

    def test_city_news_passes(self):
        self.assertEqual(self.run_one("Bayreuth: Neue Bänke im Hofgarten", "city", "Байройт", 3)[0], 1)
        self.assertEqual(self.run_one("Landkreis Bayreuth: Neue Buslinie", "district", "район Байройт", 3)[0], 1)

    def test_commune_incidents_and_major_pass(self):
        self.assertEqual(self.run_one("Pottenstein: Unfall auf der B470", "police", "Поттенштайн", 3)[0], 1)
        self.assertEqual(self.run_one("Harsdorf: Wasserpreis steigt", "district", "Харсдорф", 3, "major")[0], 1)


class BlockedSites(unittest.TestCase):
    """Nordbayerischer Kurier: статьи платные — бот не берёт их ни напрямую, ни через Google News."""

    def test_no_kurier_sources_and_tagblatt_added(self):
        urls = [s[1] for s in config.RSS_SOURCES + config.HTML_SOURCES]
        self.assertFalse([u for u in urls if "kurier.de" in u])
        self.assertIn("https://www.bayreuther-tagblatt.de/feed/", urls)

    def test_blocked(self):
        when = dt.datetime.now(TZ)
        gn = lambda pub, pub_url: sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/X",
                                               "Titel der Nachricht", "", when, True,
                                               publisher=pub, publisher_url=pub_url)
        self.assertTrue(sources.blocked(gn("Nordbayerischer Kurier", "https://www.kurier.de")))
        self.assertTrue(sources.blocked(gn("", "https://kurier.de")))
        self.assertTrue(sources.blocked(sources.lead("X", "media", "https://www.kurier.de/inhalt.a.b.html", "Titel")))
        self.assertFalse(sources.blocked(gn("Radio Mainwelle", "https://www.mainwelle.de")))
        self.assertFalse(sources.blocked(gn("Bayreuther Tagblatt", "https://www.bayreuther-tagblatt.de")))
        self.assertFalse(sources.blocked(sources.lead("X", "media", "https://www.notkurier.de/a", "Titel")))

    def test_collect_drops_kurier(self):
        when = dt.datetime.now(TZ)
        rows = [sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/A", "Kurier-Artikel", "",
                             when, True, publisher="Nordbayerischer Kurier", publisher_url="https://www.kurier.de"),
                sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/B", "Mainwelle-Artikel", "",
                             when, True, publisher="Radio Mainwelle", publisher_url="https://www.mainwelle.de")]
        state = store.empty()
        with mock.patch.object(config, "GNEWS_QUERIES", ("Bayreuth",)), \
                mock.patch.object(config, "RSS_SOURCES", ()), mock.patch.object(config, "HTML_SOURCES", ()), \
                mock.patch.object(sources, "gnews_leads", return_value=rows):
            got = sources.collect(store.Stats(state))
        self.assertEqual([r["title"] for r in got], ["Mainwelle-Artikel"])

    def test_wordpress_footer_removed(self):
        row = sources.lead("Bayreuther Tagblatt", "media", "https://www.bayreuther-tagblatt.de/x/", "Titel",
                           "<p>Der neue Markt öffnet am Dienstag.</p><p>Der Beitrag Bad Berneck: Neuer EDEKA öffnet "
                           "am 15. Dezember erschien zuerst auf Bayreuther Tagblatt.</p>")
        self.assertEqual(row["summary"], "Der neue Markt öffnet am Dienstag.")


class ShortTexts(unittest.TestCase):
    """Короткое объявление целиком — это текст; пост из одного заголовка не предлагаем."""

    def fetch(self, page):
        from bot import article
        url = "https://www.bayreuth.de/viktualienmarkt-endet-frueher/"
        with mock.patch.object(article, "get", side_effect=lambda u, **k: FakeResponse(page, u)), \
                mock.patch.object(article, "trafilatura", None):
            return article.fetch(url)

    def test_short_official_notice_is_full_text(self):
        from bot import run
        art = self.fetch(("<html><body><article><p>Der Viktualienmarkt auf dem Stadtparkett in der "
                          "Fußgängerzone Maximilianstraße endet am Donnerstag, 24. Dezember, bereits um 14 Uhr."
                          "</p></article></body></html>").encode())
        self.assertFalse(art["paywall"])
        self.assertTrue(run.has_text(art))

    def test_paywall_marker_still_counts(self):
        from bot import run
        art = self.fetch(("<html><body><article><p>Geschmückte Bäume und Krippen sind seit einigen Jahren "
                          "Tradition im Studentenwald und am Buchstein.</p><div>Plus-Artikel</div>"
                          "</article></body></html>").encode())
        self.assertTrue(art["paywall"])
        self.assertFalse(run.has_text(art))

    def test_unresolved_google_link_not_fetched(self):
        from bot import article
        row = {"url": "https://news.google.com/rss/articles/Z", "kind": "gnews"}
        with mock.patch.object(article, "resolve_gnews", side_effect=RuntimeError("429")), \
                mock.patch.object(article, "fetch") as fetch:
            art = article.original(row)
        fetch.assert_not_called()
        self.assertEqual((art["text"], art["teaser"]), ("", ""))

    def run_one(self, title):
        from bot import run
        state = store.empty()
        state["flags"]["started"] = "x"
        stats = store.Stats(state)
        when = dt.datetime.now(TZ) - dt.timedelta(minutes=30)
        leads = [sources.lead("Google News", "gnews", "https://news.google.com/rss/articles/H" + str(abs(hash(title))),
                              title, "", when, True, publisher="Onetz", channel="g")]
        art = {"url": leads[0]["url"], "text": "", "teaser": "", "published": None, "paywall": False,
               "host": "news.google.com"}

        class Ed:
            used = "fake"

            def describe(self):
                return "fake"

            def verify(self, items):
                return {it["id"]: {"ok": True, "fixes": []} for it in items}

            def edit(self, items, ctx):
                return {it["id"]: {"decision": "publish", "newsworthiness": 4, "importance": "major",
                                   "category": "fire", "place": "район Байройт", "title": "Заголовок",
                                   "paragraphs": ["Текст."]} for it in items}

        tg = FakeTG()
        with mock.patch.object(sources, "collect", return_value=leads), \
                mock.patch("bot.article.original", return_value=art), mock.patch.object(run, "Editor", Ed):
            run.run_news(tg, state, stats, dry=False)
        skipped = [s["reason"] for day in state["stats"].values() for s in day.get("skipped", [])]
        return len(tg.drafts), skipped

    def test_headline_only_waits_for_real_source(self):
        drafts, skipped = self.run_one("Landkreis Bayreuth: Scheune brennt in voller Ausdehnung")
        self.assertEqual(drafts, 0)
        self.assertIn("только заголовок, без текста", skipped)

    def test_headline_only_urgent_still_sent(self):
        self.assertEqual(self.run_one("Bayreuth: Fliegerbombe gefunden, Evakuierung läuft")[0], 1)
