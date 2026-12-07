"""Offline tests for local news filtering, editorial rules and safe migration."""
import datetime as dt
import unittest
from unittest.mock import patch

from bayreuth_news import article_path, fresh, local_issues, parse_date, render_local, render_paragraph, prepare_local, street_links
from main import migrate_pending
from science_telegram import Telegram

ARTICLE = {
    "title": "Arbeiten in Bayreuth",
    "text": "In Bayreuth wird die Teststraße wegen geplanter Bauarbeiten gesperrt. Die Stadt informiert über die Straßensperrung.",
    "date": "2026-12-07", "url": "https://www.bayreuth.de/testmeldung/",
    "source": "Stadt Bayreuth",
}
POST = {
    "ok": True, "title": "В Байройте перекроют улицу Teststraße",
    "paragraphs": ["В Bayreuth на улице Teststraße планируется перекрытие из-за дорожных работ. "
                   "О предстоящем ограничении движения сообщает городская администрация."],
    "place": "Bayreuth", "place_quote": "In Bayreuth",
    "topic": "roads", "event": "Перекрытие Teststraße из-за работ в Bayreuth",
    "claims": [{"claim": "Улица будет перекрыта",
                "quote": "In Bayreuth wird die Teststraße wegen geplanter Bauarbeiten gesperrt"}],
}


class LocalTests(unittest.TestCase):
    def test_date(self):
        self.assertEqual(parse_date("Vom 07.12.2026"), dt.date(2026, 12, 7))
        self.assertIsNone(parse_date("31.02.2026"))

    def test_freshness(self):
        today = dt.date(2026, 12, 7)
        self.assertTrue(fresh(dt.date(2026, 12, 4), today))
        self.assertFalse(fresh(dt.date(2026, 11, 20), today))
        self.assertFalse(fresh(dt.date(2026, 12, 8), today))

    def test_domain_and_article_path(self):
        self.assertTrue(article_path("district", "https://www.landkreis-bayreuth.de/der-landkreis/pressemitteilungen/detail/test"))
        self.assertTrue(article_path("police", "https://www.polizei.bayern.de/aktuelles/pressemitteilungen/112588/index.html"))
        self.assertFalse(article_path("police", "https://example.org/aktuelles/pressemitteilungen/112588/index.html"))

    def test_valid_local_post(self):
        self.assertEqual(local_issues(POST, ARTICLE), [])

    def test_outside_region(self):
        self.assertIn("Вне территории", local_issues({**POST, "place": "München"}, ARTICLE))

    def test_no_location_evidence(self):
        self.assertIn("Нет доказательства места", local_issues({**POST, "place_quote": "Erfunden"}, ARTICLE))

    def test_invented_numbers(self):
        post = {**POST, "paragraphs": [POST["paragraphs"][0] + " Работы продлятся 99 дней."]}
        self.assertIn("Числа требуют проверки", local_issues(post, ARTICLE))

    def test_old_approvals_archived(self):
        s = {"pending": {"old": {"title": "Science"}, "new": {"edition": "bayreuth24"}}}
        migrate_pending(s)
        self.assertEqual(list(s["pending"]), ["new"])
        self.assertIn("old", s["legacy_science_pending"])

    def test_render(self):
        result = render_local(POST, ARTICLE)
        self.assertTrue(result.startswith("🚧 <b>"))
        self.assertIn("07.12.2026", result)
        self.assertIn("#Байройт24", result)

    def test_road_paragraph_format(self):
        result = render_paragraph("Grünewaldstraße: с 8 декабря по 18 декабря <ремонт>.", "roads")
        self.assertIn("<b>Grünewaldstraße:</b>", result)
        self.assertIn("<b>с 8 декабря по 18 декабря</b>", result)
        self.assertIn("&lt;ремонт&gt;", result)

    def test_street_map_link(self):
        post = {**POST, "streets": [{"name": "Teststraße", "place": "Bayreuth",
                                     "quote": "In Bayreuth wird die Teststraße"}]}
        links = street_links(post, ARTICLE)
        self.assertIn("api=1&query=Teststra%C3%9Fe%2C+Bayreuth%2C+Bayern%2C+Deutschland", links["Teststraße"])
        result = render_local(post, ARTICLE)
        self.assertIn('href="https://www.google.com/maps/search/?api=1&amp;query=', result)
        self.assertIn(">Teststraße</a>", result)

    def test_unverified_street_and_wrong_town_are_not_linked(self):
        for entry in [
            {"name": "Teststraße", "place": "Bindlach", "quote": "In Bayreuth wird die Teststraße"},
            {"name": "Teststraße", "place": "Bayreuth", "quote": "invented quote"},
            {"name": "Teststraße 21", "place": "Bayreuth", "quote": "In Bayreuth wird die Teststraße"},
        ]:
            self.assertEqual(street_links({**POST, "streets": [entry]}, ARTICLE), {})

    def test_title_repetition(self):
        post = {**POST, "paragraphs": [POST["title"], POST["paragraphs"][0]]}
        self.assertIn("Первый абзац повторяет заголовок", local_issues(post, ARTICLE))

    def test_link_preview_disabled(self):
        with patch.object(Telegram, "call") as call:
            Telegram().send("admin", "Текст")
        self.assertEqual(call.call_args.kwargs["link_preview_options"], {"is_disabled": True})


if __name__ == "__main__":
    unittest.main()
