"""Offline tests for local news filtering, editorial rules and safe migration."""
import datetime as dt
import unittest
from test_bayreuth_digest import TestDigests
from unittest.mock import Mock, patch
from bs4 import BeautifulSoup
from bayreuth_services import collect_services, selected_services, public_phone, render_services
from bayreuth_alerts import dashboard_ids, parse_detail, scan_alerts, render_alert, check_alerts, group_alerts, render_group, hazard

from bayreuth_news import article_path, fresh, local_issues, parse_date, render_local, render_paragraph, prepare_local, street_links, priority_rank, confirmed_importance, choose, police_feed_rows
from main import migrate_pending
from science_sources import article_fingerprint, known_fingerprints, remember
from bayreuth_weather import forecast_due, render_forecast, forecast_params, send_forecast
from science_telegram import Telegram, MediaUnavailable
from bayreuth_covers import COVERS, cover_for, cover_path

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
    def test_article_fingerprint_duplicate(self):
        text = "In Bayreuth finden ab Montag umfangreiche Bauarbeiten statt. Die Straße ist während der Arbeiten für Fahrzeuge gesperrt."
        fp = article_fingerprint(text)
        self.assertTrue(fp)
        self.assertEqual(fp, article_fingerprint(text.upper().replace(".", "!")))
        self.assertNotEqual(fp, article_fingerprint(text + " Die Arbeiten wurden verlängert."))
        self.assertEqual(article_fingerprint("kurz"), "")

    def test_fingerprints_saved_for_review_and_publication(self):
        state = {"urls": [], "titles": [], "events": [], "topics": [], "sources": [], "pending": {}}
        fp = "test-fingerprint"
        draft = {"link": "https://www.bayreuth.de/testmeldung/", "article_fingerprint": fp}
        remember(state, draft)
        self.assertIn(fp, known_fingerprints(state))
        remember(state, draft, published=True)
        self.assertEqual(state["article_fingerprints"], [fp])
        self.assertIn("pending-fp", known_fingerprints({"pending": {"id": {"article_fingerprint": "pending-fp"}}}))

    def weather_fixture(self):
        day = dt.date(2026, 12, 8)
        now = dt.datetime(2026, 12, 8, 5, 30, tzinfo=dt.timezone.utc)
        dates = [(day + dt.timedelta(days=i)).isoformat() for i in range(4)]
        data = {"latitude": 49.95, "longitude": 11.60, "timezone": "Europe/Berlin",
                "hourly": {"time": [dates[0] + "T08:00", dates[0] + "T14:00", dates[0] + "T20:00"],
                           "temperature_2m": [-2, 1, 0], "apparent_temperature": [-5, -2, -3],
                           "precipitation_probability": [30, 60, 10],
                           "wind_speed_10m": [10, 15, 8], "wind_gusts_10m": [20, 25, 16]},
                "daily": {"time": dates, "weather_code": [66, 3, 71, 2],
                          "temperature_2m_min": [-3, -1, -2, 0],
                          "temperature_2m_max": [2, 3, 1, 4],
                          "precipitation_probability_max": [60, 20, 50, 10],
                          "sunrise": [d + "T07:56" for d in dates],
                          "sunset": [d + "T16:13" for d in dates]}}
        return now, data

    def test_forecast_render_and_missing_values(self):
        now, data = self.weather_fixture()
        text = render_forecast(data, now, ([], False))
        self.assertIn("08.12.2026", text)
        self.assertIn("Утро:</b> -2°C", text)
        self.assertIn("30% осадки", text)
        self.assertIn("11.12", text)
        self.assertNotIn("Восход", text)
        self.assertNotIn("Порывы ветра", text)
        self.assertLess(len(BeautifulSoup(text, "html.parser").get_text()), 700)
        self.assertIn("Проверка предупреждений неполная", text)
        self.assertIn("Open-Meteo.com", text)
        data["hourly"]["apparent_temperature"][0] = None
        self.assertNotIn("н/д", render_forecast(data, now))
        data["latitude"] = 0
        with self.assertRaises(ValueError):
            render_forecast(data, now)

    def test_weather_schedule_dst_and_dedup(self):
        winter = dt.datetime(2026, 12, 8, 5, 30, tzinfo=dt.timezone.utc)
        summer = dt.datetime(2026, 7, 8, 4, 30, tzinfo=dt.timezone.utc)
        for now in (winter, summer):
            self.assertTrue(forecast_due(now, {}))
            self.assertFalse(forecast_due(now - dt.timedelta(hours=1), {}))
        self.assertFalse(forecast_due(winter, {"weather_last_date": "2026-12-08"}))

    def test_weather_preview_does_not_modify_state(self):
        now, data = self.weather_fixture()
        tg, state = Mock(), {}
        with patch("bayreuth_weather.env", return_value="true"), patch("bayreuth_weather.load_forecast", return_value=data), patch("bayreuth_weather.scan_alerts", return_value=([], True)):
            self.assertTrue(send_forecast(tg, state, "admin", "channel", "admin", True, now))
        self.assertEqual(state, {})
        self.assertEqual(tg.send.call_args.args[0], "admin")
        self.assertEqual(tg.send.call_args.kwargs["image"]["fallback"], "cover:weather")
        self.assertIn("°C", tg.send.call_args.kwargs["image"]["title"])

    def test_weather_production_requires_opt_in(self):
        now, _ = self.weather_fixture()
        tg = Mock()
        with patch("bayreuth_weather.env", return_value=""), patch("bayreuth_weather.load_forecast") as fetch:
            self.assertFalse(send_forecast(tg, {}, "admin", "channel", "review", False, now))
        fetch.assert_not_called()
        tg.send.assert_not_called()

    def alert_fixture(self):
        now = dt.datetime(2026, 12, 8, 4, tzinfo=dt.timezone.utc)
        row = {"id": "mow.test-123", "sent": "2026-12-08T03:00:00+00:00",
               "expires": "2026-12-08T08:00:00+00:00",
               "payload": {"data": {"msgType": "Alert", "provider": "DWD", "valid": True}}}
        detail = {"status": "Actual", "scope": "Public", "msgType": "Alert",
                  "sender": "DWD", "sent": row["sent"],
                  "info": [{"language": "DE", "severity": "Severe", "urgency": "Immediate",
                            "expires": row["expires"], "headline": "Amtliche Unwetterwarnung",
                            "area": [{"areaDesc": "Stadt Bayreuth"}]}]}
        return now, row, detail

    def test_alert_dedup_and_priority(self):
        now, row, detail = self.alert_fixture()
        def fetch(path):
            return [row] if "/dashboard/" in path else detail
        result, complete = scan_alerts(now, fetch)
        self.assertTrue(complete)
        self.assertEqual(len(result), 1)
        self.assertEqual(len(result[0]["regions"]), 2)
        text, image = render_alert(result[0])
        self.assertEqual(image, "cover:urgent")
        self.assertIn("Amtliche Unwetterwarnung", text)
        self.assertIn("Stadt Bayreuth", text)

    def test_ice_warnings_grouped_without_merging_scope_or_time(self):
        now, row, detail = self.alert_fixture()
        first = parse_detail(row["id"], detail, ["Bayreuth (город)"], "DWD", now)
        first.update(headline="Amtliche UNWETTERWARNUNG vor GLATTEIS",
                     areas=["Gemeinde Nordhalben, Stadt Nürnberg und 204 weitere"])
        second = {**first, "id": "second", "key": "second", "severity": "moderate",
                  "headline": "Amtliche WARNUNG vor MARKANTER GLÄTTE",
                  "regions": ["Landkreis Bayreuth (район)"],
                  "onset": first["onset"] + dt.timedelta(hours=1),
                  "url": "https://warnung.bund.de/meldungen/second"}
        groups = group_alerts([first, second])
        self.assertEqual(len(groups), 1)
        text, image = render_group(groups[0])
        self.assertEqual(image, "cover:urgent")
        self.assertIn("Гололёд", text)
        self.assertIn("Сильная скользкость", text)
        self.assertIn("Байройт (город)", text)
        self.assertIn("район Байройт", text)
        self.assertNotIn("Nordhalben", text)
        self.assertNotIn("Nürnberg", text)
        self.assertIn(first["url"], text)
        self.assertIn(second["url"], text)
        self.assertIn("Точные границы — по ссылкам.", text)
        self.assertNotIn("Заголовок (DE)", text)
        self.assertNotIn("Опубликовано:", text)
        self.assertLess(len(text), 1000)
        self.assertEqual(len(group_alerts([first, {**second, "headline": "Amtliche WARNUNG vor NEBEL"}])), 2)

    def test_matching_glaze_warnings_show_each_period_once_with_all_zone_links(self):
        now, row, detail = self.alert_fixture()
        first = parse_detail(row["id"], detail, ["Bayreuth (город)"], "DWD", now)
        first.update(headline="Amtliche WARNUNG vor MARKANTER GLÄTTE", severity="moderate")
        second = {**first, "regions": ["Landkreis Bayreuth (район)"],
                  "url": "https://warnung.bund.de/meldungen/district"}
        third = {**second, "onset": first["onset"] + dt.timedelta(hours=1),
                 "url": "https://warnung.bund.de/meldungen/update"}
        from bayreuth_alerts import short_period
        text, _ = render_group([first, third, second])
        self.assertEqual(text.count(short_period(first)), 1)
        self.assertEqual(text.count(short_period(third)), 1)
        for alert in (first, second, third):
            self.assertEqual(text.count(alert["url"]), 1)

    def test_unknown_alert_not_translated_or_grouped(self):
        now, row, detail = self.alert_fixture()
        alert = parse_detail(row["id"], detail, ["Bayreuth (город)"], "DWD", now)
        self.assertIsNone(hazard(alert))
        self.assertEqual(len(group_alerts([alert, alert])), 2)
        self.assertIn(alert["headline"], render_alert(alert)[0])


    def test_warning_update_without_content_change_is_silent(self):
        from bayreuth_alerts import semantic_key
        now, row, detail = self.alert_fixture()
        alert = parse_detail(row["id"], detail, ["Bayreuth"], "DWD", now)
        current = dt.datetime.now(dt.timezone.utc)
        alert["expires"] = current + dt.timedelta(hours=2)
        update = {**alert, "id": "updated", "key": "updated", "kind": "update",
                  "sent": current, "onset": current}
        self.assertEqual(semantic_key(alert), semantic_key(update))
        for change in ({"severity": "moderate"}, {"expires": alert["expires"] + dt.timedelta(hours=1)},
                       {"regions": ["Landkreis Bayreuth"]}, {"areas": ["Andere Zone"]},
                       {"instruction": "Neue Empfehlung"}, {"headline": "Andere Gefahr"}):
            self.assertNotEqual(semantic_key(update), semantic_key({**update, **change}))
        state = {"alert_seen": {alert["key"]: current.isoformat()}}
        tg = Mock()
        with patch("bayreuth_alerts.scan_alerts", return_value=([alert, update], True)), patch("bayreuth_alerts.save_state"):
            self.assertEqual(check_alerts(tg, state, "admin", False), 0)
        tg.send.assert_not_called()
        self.assertIn(semantic_key(alert), state["alert_signatures"])
        with patch("bayreuth_alerts.scan_alerts", return_value=([{**update, "severity": "moderate"}], True)), patch("bayreuth_alerts.save_state"):
            self.assertEqual(check_alerts(tg, state, "admin", False), 1)
        tg.send.assert_called_once()

    def test_alert_filters(self):
        now, row, detail = self.alert_fixture()
        self.assertEqual(dashboard_ids([{**row, "expires": row["sent"]}], now), [])
        for bad in [{**detail, "status": "Test"}, {**detail, "msgType": "Cancel"},
                    {**detail, "scope": "Private"}, {**detail, "info": []}]:
            self.assertIsNone(parse_detail(row["id"], bad, ["Bayreuth"], "DWD", now))
        info = detail["info"][0]
        self.assertIsNone(parse_detail(row["id"], {**detail, "info": [{**info, "headline": "Probewarnung"}]},
                                       ["Bayreuth"], "DWD", now))
        self.assertIsNone(parse_detail(row["id"], {**detail, "info": [{**info, "expires": row["sent"]}]},
                                       ["Bayreuth"], "DWD", now))

    def test_referenced_withdrawal_and_all_clear(self):
        now, row, detail = self.alert_fixture()
        ref = "DWD,old-id,2026-12-08T02:00:00+00:00"
        for kind, response, expected in (("Cancel", [], "Отзыв"), ("Update", ["AllClear"], "отбой")):
            item = {**detail, "msgType": kind, "references": ref,
                    "info": [{**detail["info"][0], "responseType": response, "expires": row["sent"]}]}
            alert = parse_detail(row["id"], item, ["Bayreuth"], "DWD", now)
            self.assertIn(expected, render_alert(alert)[0])
            self.assertNotIn("08:00", render_alert(alert)[0])
            self.assertIsNone(parse_detail(row["id"], {**item, "references": ""}, ["Bayreuth"], "DWD", now))

    def test_alert_partial_failure(self):
        now, row, detail = self.alert_fixture()
        def fetch(path):
            if "094720000000" in path:
                raise TimeoutError()
            return [row] if "/dashboard/" in path else detail
        result, complete = scan_alerts(now, fetch)
        self.assertFalse(complete)
        self.assertEqual(len(result), 1)
        self.assertEqual(len(result[0]["regions"]), 1)

    def test_alert_monitor_respects_history(self):
        now, row, detail = self.alert_fixture()
        alert = parse_detail(row["id"], detail, ["Bayreuth"], "DWD", now)
        alert["expires"] = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
        state = {"alert_seen": {alert["key"]: dt.datetime.now(dt.timezone.utc).isoformat()}}
        tg = Mock()
        with patch("bayreuth_alerts.scan_alerts", return_value=([alert], True)):
            self.assertEqual(check_alerts(tg, state, "admin", True), 0)
        tg.send.assert_not_called()

    def test_city_priority(self):
        self.assertLess(priority_rank("Bayreuth"), priority_rank("Bindlach"))
        self.assertEqual(priority_rank("Laineck"), priority_rank("Bayreuth"))
        self.assertEqual(priority_rank("Wolfsbach"), priority_rank("Bayreuth"))
        self.assertLess(priority_rank("Bindlach", "major"), priority_rank("Bayreuth"))
        self.assertLess(priority_rank("Eckersdorf", "urgent"), priority_rank("Bayreuth", "major"))
        self.assertLess(priority_rank("Bayreuth", "major"), priority_rank("Bindlach", "major"))

    def test_importance_requires_source_evidence(self):
        self.assertEqual(confirmed_importance({"importance": "major", "importance_quote": "erfunden"}, ARTICLE), "normal")
        self.assertEqual(confirmed_importance({"importance": "urgent"}, ARTICLE), "normal")
        quote = "Die Stadt warnt vor akuter Gefahr und fordert zur sofortigen Evakuierung auf."
        article = {**ARTICLE, "text": quote}
        self.assertEqual(confirmed_importance({"importance": "urgent", "importance_quote": quote}, article), "urgent")

    def test_shortlist_priority_order(self):
        ai = Mock()
        ai.ask.return_value = {"picks": [
            {"id": 0, "place": "Bindlach", "importance": "normal"},
            {"id": 1, "place": "Bayreuth", "importance": "normal"},
            {"id": 2, "place": "Eckersdorf", "importance": "major"},
            {"id": 3, "place": "Laineck", "importance": "normal"},
        ]}
        with patch("bayreuth_news.history", return_value={}):
            result = choose(ai, [{"title": str(i)} for i in range(4)], {})
        self.assertEqual([x["title"] for x in result], ["2", "1", "3", "0"])

    def test_police_rss_local_filter(self):
        content = b"""<rss version="2.0"><channel><title>Polizei</title>
        <item><title>Meldung in Bayreuth</title><link>https://www.polizei.bayern.de/aktuelles/pressemitteilungen/12345/index.html</link>
        <description>Bayreuth.</description><pubDate>Mon, 07 Dec 2026 23:30:00 GMT</pubDate></item>
        <item><title>Meldung in Muenchen</title><link>https://www.polizei.bayern.de/aktuelles/pressemitteilungen/12346/index.html</link>
        <description>Muenchen.</description><pubDate>Mon, 07 Dec 2026 23:30:00 GMT</pubDate></item>
        <item><title>Alte Meldung Bayreuth</title><link>https://www.polizei.bayern.de/aktuelles/pressemitteilungen/12347/index.html</link>
        <pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate></item>
        <item><title>Fremde Meldung Bayreuth</title><link>https://example.org/aktuelles/pressemitteilungen/12348/index.html</link></item>
        </channel></rss>"""
        feed_url = "https://www.polizei.bayern.de/rss_aktuelle_mitteilungen.xml"
        today = dt.date(2026, 12, 8)
        rows = police_feed_rows(content, "Polizei", feed_url, today, set())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["date"], "2026-12-08")
        self.assertEqual(rows[0]["kind"], "police")
        self.assertEqual(police_feed_rows(content, "Polizei", feed_url, today, {rows[0]["url"]}), [])

    def test_additional_municipal_paths(self):
        for kind, url in [
            ("creussen", "https://www.stadt-creussen.de/nachrichten/artikel/vollsperrung-der-gv-strasse-kleinweiglareuth-grossweiglareuth-bei-creussen"),
            ("badberneck", "https://www.badberneck.de/nachrichten/artikel/eichenprozessionsspinner"),
            ("goldkronach", "https://www.goldkronach.de/news/13/1313811/aktuelles/kirchgasse-vollsperrung.html"),
        ]:
            self.assertTrue(article_path(kind, url))
            self.assertFalse(article_path(kind, url.replace(url.split("/")[2], "example.org")))

    def test_expanded_source_paths(self):
        for kind, url in [
            ("road_authority", "https://www.stbabt.bayern.de/service/medien/pressemitteilungen/2026/70/index.html"),
            ("fire_district", "https://www.kfv-bayreuth.de/2026/09/folgenschwerer-unfall-mit-einem-lkw-auf-der-st-2184/"),
            ("hospital", "https://klinikum-bayreuth.de/aktuell/news/artikel/daisy-award-fuer-anja-oezdemir"),
            ("bindlach", "https://www.bindlacher-nachrichten.de/dg/de/aktuelles_a/vollsperrung-griesbrueckenweg-2118/"),
            ("eckersdorf", "https://www.eckersdorf.de/news/1/1320004/nachrichten/digitales-rathaus-eckersdorf.html"),
            ("heinersreuth", "https://www.heinersreuth.de/news/1/1268687/nachrichten/abfallwirtschaft-viele-services-bequem-online-erledigen.html"),
            ("mistelgau", "https://www.mistelgau.de/nachrichten/artikel/22-regionaler-kuenstlermarkt-in-mistelgau"),
            ("weidenberg", "https://weidenberg.de/strassensperrung-obere-marktstrasse-neue-strasse"),
        ]:
            with self.subTest(kind=kind):
                self.assertTrue(article_path(kind, url))
                self.assertFalse(article_path(kind, url.replace(url.split("/")[2], "example.org")))
        self.assertFalse(article_path("weidenberg", "https://www.weidenberg.de/impressum"))

    def test_german_dates(self):
        for value in ("4 Dezember, 2026", "04. Dezember 2026", "04 Dez 2026", "04.\u200b12.\u200b2026"):
            self.assertEqual(parse_date(value), dt.date(2026, 12, 4))
        self.assertIsNone(parse_date("31. Februar 2026"))

    def test_county_service_links(self):
        title = "Müllabfuhrkalender 2027"
        body = "Der Abfuhrkalender ist online. Die kostenlose Abfall-App steht bereit."
        rows = collect_services(BeautifulSoup("", "html.parser"),
                                "https://www.landkreis-bayreuth.de/news/test",
                                title, body, "district")
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["url"].endswith("/abfuhrkalender"))
        self.assertTrue(rows[1]["url"].endswith("/abfall-app"))
        post = {"service_ids": [{"id": 0, "label": "Календарь"}, {"id": 99, "label": "Ложная ссылка"}]}
        self.assertEqual(len(selected_services(post, {"services": rows})), 1)
        self.assertIn("Календарь вывоза отходов", render_services(post, {"services": rows}))

    def test_article_links_not_navigation_or_unknown_domains(self):
        soup = BeautifulSoup('<nav><p>Navigation <a href="/menu">Menu</a></p></nav>'
                             '<p>Anmeldung zum Kurs <a href="/kurs">hier buchen</a>.</p>'
                             '<p>Andere <a href="https://example.org">Website</a>.</p>', "html.parser")
        text = soup.get_text(" ", strip=True)
        rows = collect_services(soup, "https://www.bayreuth.de/test", "Kurs", text, "city")
        self.assertEqual([x["url"] for x in rows], ["https://www.bayreuth.de/kurs"])

    def test_public_phone_evidence(self):
        quote = "Das Amt erreichen Sie unter Telefon 0921 123456."
        article = {**ARTICLE, "text": quote}
        post = {**POST, "public_phone": {"number": "0921 123456", "quote": quote}}
        self.assertEqual(public_phone(post, article), "+49 921123456")
        self.assertEqual(public_phone({**post, "topic": "police"}, article), "")
        self.assertEqual(public_phone(post, ARTICLE), "")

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

    def test_cover_files_and_topics(self):
        for category in COVERS:
            path = cover_path("cover:" + category)
            self.assertTrue(path.is_file(), category)
            with path.open("rb") as stream:
                self.assertEqual(stream.read(8), b"\x89PNG\r\n\x1a\n")
        self.assertEqual(cover_for(POST), "cover:roads")
        self.assertEqual(cover_for({**POST, "importance": "urgent"}), "cover:urgent")
        self.assertEqual(cover_for({**POST, "importance": "major"}), "cover:roads")
        self.assertEqual(cover_for({"topic": "city", "place": "Bindlach"}), "cover:district")
        self.assertEqual(cover_for({"topic": "health", "place": "Bayreuth"}), "cover:important")
        self.assertIsNone(cover_path("cover:../../secret"))

    def test_short_post_with_cover(self):
        tg = Telegram()
        with patch.object(tg, "photo") as photo, patch.object(tg, "call") as call:
            tg.send("admin", "Текст", image="cover:roads")
        photo.assert_called_once_with("admin", "Текст", "cover:roads", None)
        call.assert_not_called()

    def test_long_post_keeps_full_text(self):
        tg = Telegram()
        text = "Новость " * 180
        buttons = [[{"text": "OK", "callback_data": "ok"}]]
        with patch.object(tg, "photo") as photo, patch.object(tg, "call") as call:
            tg.send("admin", text, image="cover:roads", buttons=buttons)
        photo.assert_called_once_with("admin", "", "cover:roads")
        self.assertEqual(call.call_args.kwargs["text"], text)
        self.assertEqual(call.call_args.kwargs["reply_markup"], {"inline_keyboard": buttons})

    def test_cover_failure_preserves_news(self):
        tg = Telegram()
        with patch.object(tg, "photo", side_effect=MediaUnavailable()), patch.object(tg, "call") as call:
            tg.send("admin", "Текст", image="cover:roads")
        self.assertEqual(call.call_args.kwargs["text"], "Текст")

    def test_local_photo_upload(self):
        tg = Telegram()
        with patch("science_telegram.requests.post") as request:
            request.return_value.json.return_value = {"ok": True, "result": {"message_id": 1}}
            tg.photo("admin", "Текст", "cover:roads")
        self.assertEqual(request.call_args.kwargs["files"]["photo"][2], "image/png")
        self.assertTrue(request.call_args.kwargs["files"]["photo"][1].startswith(b"\x89PNG\r\n\x1a\n"))

    def test_link_preview_disabled(self):
        with patch.object(Telegram, "call") as call:
            Telegram().send("admin", "Текст")
        self.assertEqual(call.call_args.kwargs["link_preview_options"], {"is_disabled": True})



class AuditSafetyTests(unittest.TestCase):
    def test_direct_publication_disabled(self):
        from main import main
        with patch("main.env", side_effect=lambda key, default="": "channel" if key == "TARGET" else default):
            with self.assertRaises(ValueError):
                main()

    def test_expired_draft_and_uncertain_send(self):
        import time
        from science_telegram import process_approvals, draft_expired
        now = time.time()
        self.assertTrue(draft_expired({"created": now - 49*3600}, now))
        self.assertFalse(draft_expired({"created": now - 3600}, now))
        old = {"created": now - 49*3600, "link": "https://www.bayreuth.de/old", "text":"old"}
        state = {"pending": {"old": old, "uncertain": {"created": now-10, "delivery_uncertain": True, "text":"new"}}, "tg_offset":0, "urls":[], "titles":[], "events":[], "topics":[], "sources":[]}
        tg = Mock()
        tg.call.return_value = [{"update_id": i, "callback_query": {"from":{"id":123}, "data":"pub:"+key, "id":str(i),"message":{"chat":{"id":123}}}} for i,key in enumerate(("old","uncertain"),1)]
        with patch("science_telegram.save_state"), patch("science_telegram.checkpoint_state"):
            process_approvals(tg,state,"123","456")
        tg.send.assert_not_called()
        self.assertNotIn("old",state["pending"])
        self.assertIn("uncertain",state["pending"])

    def test_malformed_picks_is_provider_error(self):
        from bayreuth_news import choose
        from science_editor import GeminiUnavailable
        ai = Mock()
        with patch("bayreuth_news.history", return_value={}):
            for response in ({}, {"picks": None}, {"picks": [{"id": True}]}):
                ai.ask.return_value = response
                with self.assertRaises(GeminiUnavailable):
                    choose(ai, [{"title": "Bayreuth"}], {})

    def test_editorial_routes_and_retry(self):
        from bayreuth_reserve import FreeRouter
        router = FreeRouter()
        router.key = "test"
        reply = Mock(status_code=200)
        reply.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": '{"picks":[]}'}}]}
        with patch("bayreuth_reserve.requests.post", return_value=reply) as send, patch("bayreuth_reserve.reserve_attempt"):
            self.assertEqual(router.ask("select", {"candidates": []}), {"picks": []})
            self.assertEqual(send.call_args.kwargs["json"]["reasoning"], {"effort": "minimal"})
            reply.json.return_value["model"] = "nvidia/nemotron-3.5-super-vl:free"
            reply.json.return_value["choices"][0]["message"]["content"] = '{"verdict":"fix"}'
            self.assertEqual(router.ask("audit", {"article": {}, "post": {}})["verdict"], "fix")
            self.assertEqual(send.call_args.kwargs["json"]["model"], "nvidia/nemotron-3.5-super-vl:free")
            self.assertEqual(send.call_args.kwargs["json"]["reasoning"], {"enabled": False})

    def test_road_dateline_before_end_of_works(self):
        from bs4 import BeautifulSoup
        from bayreuth_news import dateline
        page = BeautifulSoup("<h1>PRESSEMITTEILUNG 89/2026</h1><p>Bayreuth, den 20.11.26</p>"
                             "<h2>Arbeiten bis zum 4. Dezember 2026</h2>", "html.parser")
        self.assertEqual(dateline(page, "road_authority").isoformat(), "2026-11-20")

    def test_release_only_uncheckpointed_modern_reservations(self):
        from bayreuth_shared import SharedHistory
        sh = SharedHistory.__new__(SharedHistory)
        sh.sha = "base"
        row = dict(status="reserved", owner="editor", created=10, outbox_protocol=1)
        sh.read = lambda: {"records": [dict(row, id="absent"), dict(row, id="pending"),
                                       dict(row, id="legacy", outbox_protocol=0)]}
        sh.write = Mock(return_value=True)
        sh.recover_editor({"pending": {"pending": {}}}, now=2000)
        self.assertEqual([r["status"] for r in sh.write.call_args.args[0]["records"]],
                         ["retryable", "reserved", "reserved"])

    def test_unknown_gemini_billing_uses_zero_price_route(self):
        from science_editor import Gemini
        with patch.dict("os.environ", {"GEMINI_FREE_TIER_CONFIRMED": "", "GEMINI_MODEL": "gemini-3.5-flash-lite"}):
            self.assertTrue(Gemini.for_news().use_reserve)
        with patch.dict("os.environ", {"GEMINI_FREE_TIER_CONFIRMED": "true", "GEMINI_MODEL": "unverified-model"}):
            self.assertTrue(Gemini.for_news().use_reserve)

    def test_quota_no_retry(self):
        from science_editor import Gemini
        ai=Gemini()
        with patch("science_editor.requests.post") as req:
            req.return_value.status_code=429
            with self.assertRaises(RuntimeError):
                ai.ask("test",{})
            self.assertEqual(req.call_count,1)
            with self.assertRaises(RuntimeError):
                ai.ask("test",{})
            self.assertEqual(req.call_count,1)


class VisualTests(unittest.TestCase):
    def test_dynamic_cards_render_and_keep_unknown_fallback(self):
        import io
        from PIL import Image
        from bayreuth_cards import news_card, render_card, is_card
        ordinary = {**POST, "topic": "city", "importance": "normal"}
        self.assertTrue(is_card(news_card(ordinary, "cover:city")))
        self.assertEqual(news_card({**ordinary, "topic": "unknown"}, "cover:city"), "cover:city")
        for importance in ("normal", "major", "urgent"):
            spec = news_card({**POST, "importance": importance}, "cover:roads")
            self.assertTrue(is_card(spec))
            image = Image.open(io.BytesIO(render_card(spec)))
            self.assertEqual(image.size, (1000, 500))
            self.assertEqual(image.format, "PNG")
        spec = news_card({**POST, "title": "Длинное название " * 12}, "cover:roads")
        self.assertTrue(render_card(spec).startswith(b"\x89PNG"))

    def test_public_links_no_approval_callbacks(self):
        from science_telegram import public_buttons
        link = "https://www.google.com/maps/search/?api=1&amp;query=Test"
        text = f'<a href="{link}">улица</a>'
        buttons = public_buttons(text, ARTICLE["url"])
        self.assertEqual(len(buttons[0]), 2)
        self.assertEqual(buttons[0][1]["url"], link.replace("&amp;", "&"))
        self.assertEqual(len(public_buttons(text + '<a href="https://www.google.com/maps/search/?query=Other">x</a>', ARTICLE["url"])[0]), 1)
        self.assertEqual(public_buttons("", "javascript:alert(1)"), [])
        self.assertTrue(all("callback_data" not in b for b in buttons[0]))

    def test_dynamic_photo_upload_and_fallback(self):
        from bayreuth_cards import news_card
        spec = news_card(POST, "cover:roads")
        tg = Telegram()
        with patch("science_telegram.requests.post") as req:
            req.return_value.json.return_value = {"ok": True, "result": {"message_id": 1}}
            tg.send("admin", "Текст", image=spec)
            self.assertTrue(req.call_args.kwargs["files"]["photo"][1].startswith(b"\x89PNG"))
            with patch("science_telegram.render_card", side_effect=OSError):
                tg.send("admin", "Текст", image=spec)
                self.assertTrue(req.call_args.kwargs["files"]["photo"][1].startswith(b"\x89PNG"))

    def test_long_dynamic_post_single_text_message(self):
        from bayreuth_cards import news_card
        tg = Telegram()
        text = "Новость " * 180
        with patch.object(tg, "photo") as photo, patch.object(tg, "call") as call:
            tg.send("admin", text, image=news_card(POST, "cover:roads"))
        photo.assert_not_called()
        self.assertEqual(call.call_args.kwargs["text"], text)


class DesignPreviewTests(unittest.TestCase):
    def test_preview_private_no_approval(self):
        from main import design_preview
        with patch("main.env", side_effect=lambda key, default="": {"ADMIN_CHAT_ID": "admin", "TELEGRAM_BOT_TOKEN": "test"}.get(key, default)), patch("main.Telegram") as tg, patch("main.render_card") as render:
            tg.return_value.photo.return_value = {"message_id": 42}
            self.assertEqual(design_preview(), 0)
            self.assertEqual(render.call_count, 3)
            self.assertEqual(tg.return_value.photo.call_count, 3)
            args = tg.return_value.photo.call_args.args
            self.assertEqual(args[0], "admin")
            self.assertIn("ТЕСТ ОФОРМЛЕНИЯ", args[1])
            self.assertTrue(all("callback_data" not in b for row in args[3] for b in row))
            tg.return_value.send.assert_not_called()


class PictogramTests(unittest.TestCase):
    def test_all_twelve_icons_visible_and_distinct(self):
        from PIL import Image, ImageDraw
        from bayreuth_icons import ICON_NAMES, draw_icon
        results = set()
        for name in ICON_NAMES:
            im = Image.new("RGB", (200, 200), "#172637")
            draw_icon(ImageDraw.Draw(im), name, 25, 25, 150, "#eab52d")
            self.assertGreater(sum(pixel != (23, 38, 55) for pixel in im.getdata()), 200, name)
            self.assertEqual(im.getpixel((0, 0)), (23, 38, 55))
            results.add(im.tobytes())
        self.assertEqual(len(results), 12)

    def test_topic_and_priority_mapping(self):
        from bayreuth_icons import icon_for
        self.assertEqual(icon_for("alerts", "urgent"), "siren")
        self.assertEqual(icon_for("alerts", "major"), "warning")
        self.assertEqual(icon_for("roads", "major"), "roads")
        self.assertEqual(icon_for("waste", "normal"), "utilities")
        self.assertEqual(icon_for("community", "normal"), "city")

    def test_card_reserved_icon_column(self):
        import io
        from PIL import Image
        from bayreuth_cards import card_spec, render_card, COLORS
        for topic in ("roads", "transport", "events", "weather", "police", "fire",
                      "utilities", "schools", "health", "city", "alerts", "community"):
            spec = card_spec(topic, "major", "Очень длинный заголовок " * 12,
                             "Байройт", "cover:city")
            im = Image.open(io.BytesIO(render_card(spec)))
            self.assertEqual(im.size, (1000, 500))
            colors = im.crop((812, 177, 955, 320)).getcolors(100000)
            self.assertTrue(any(rgb == (234,181,45) for _, rgb in colors), topic)
            self.assertFalse(any(rgb == (255,255,255) for _, rgb in colors), topic)
            self.assertEqual(im.getpixel((1,1)), (234,181,45))



    def test_exact_public_address_map(self):
        from bayreuth_news import street_links, render_local
        article = {"title": "Arbeiten in Bayreuth", "text": "Das Verwaltungsgebäude in der Wilhelm-Pitz-Straße 1 ist betroffen.",
                   "date": "2026-12-07", "url": "https://www.bayreuth.de/testmeldung/", "source": "Stadt Bayreuth"}
        post = {"title": "Перебои связи в администрации", "paragraphs": ["Телефонная связь ограничена.", "Адрес: Wilhelm-Pitz-Straße 1"],
                "place": "Bayreuth", "topic": "city", "streets": [{"name": "Wilhelm-Pitz-Straße", "place": "Bayreuth",
                    "quote": "Wilhelm-Pitz-Straße 1"}]}
        links = street_links(post, article)
        self.assertIn("Wilhelm-Pitz-Stra%C3%9Fe+1%2C+Bayreuth", links["Wilhelm-Pitz-Straße"])
        self.assertEqual(links["Wilhelm-Pitz-Straße"], links["Wilhelm-Pitz-Straße 1"])
        from bs4 import BeautifulSoup
        text = render_local(post, article)
        self.assertEqual(BeautifulSoup(text, "html.parser").get_text().count("Wilhelm-Pitz-Straße"), 1)
        self.assertEqual(BeautifulSoup(text, "html.parser").get_text().count("Bayreuth"), 2)
        for changed in ({**post, "topic": "police"}, {**post, "paragraphs": ["Адрес: Wilhelm-Pitz-Straße 9"]}):
            self.assertNotIn("Stra%C3%9Fe+1%2C", street_links(changed, article)["Wilhelm-Pitz-Straße"])
        range_article = {**article, "text": "Wilhelm-Pitz-Straße 1–9"}
        self.assertNotIn("Stra%C3%9Fe+1%2C", street_links(post, range_article)["Wilhelm-Pitz-Straße"])



    def test_external_ai_outage_has_bounded_attempts(self):
        from science_editor import Gemini, GeminiUnavailable
        ai = Gemini()
        ai.models = ["test-model"]
        with patch("science_editor.requests.post") as req, patch("science_editor.time.sleep"):
            req.return_value.status_code = 503
            with self.assertRaisesRegex(GeminiUnavailable, "HTTP 503"):
                ai.ask("test", {})
            self.assertEqual(req.call_count, 2)
            with self.assertRaises(GeminiUnavailable):
                ai.ask("test", {})
            self.assertEqual(req.call_count, 2)


    def test_free_reserve_switch_and_price_ceiling(self):
        from science_editor import Gemini
        from bayreuth_reserve import FreeRouter
        ai = Gemini()
        ai.models = ["test-model"]
        ai.reserve = FreeRouter()
        ai.reserve.key = "fake-test-key"
        ai.key = "fake-gemini-key"
        with patch("science_editor.requests.post") as req, patch("science_editor.time.sleep"), patch("bayreuth_reserve.reserve_attempt") as count:
            google = Mock(status_code=503)
            free = Mock(status_code=200)
            free.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}]}
            req.side_effect = [google, google, free, free]
            self.assertEqual(ai.ask("test", {}), {"ok": True})
            self.assertEqual(ai.ask("test", {}), {"ok": True})
            self.assertEqual(req.call_count, 4)
            self.assertEqual(count.call_count, 2)
            payload = req.call_args.kwargs["json"]
            self.assertEqual(payload["model"], "openrouter/free")
            self.assertEqual(payload["provider"]["max_price"], {"prompt": 0, "completion": 0})
            self.assertEqual(payload["response_format"]["type"], "json_object")

    def test_reserve_rolling_quota_counts_failed_attempts(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from bayreuth_reserve import reserve_attempt, DAILY_LIMIT, ReserveUnavailable
        with TemporaryDirectory() as folder:
            p = Path(folder) / "quota.json"
            for _ in range(DAILY_LIMIT):
                reserve_attempt(p, now=100000)
            with self.assertRaises(ReserveUnavailable):
                reserve_attempt(p, now=100001)
            reserve_attempt(p, now=186401)

    def test_reserve_refuses_non_json_or_rate_limit(self):
        from bayreuth_reserve import FreeRouter, ReserveUnavailable
        ai = FreeRouter()
        ai.key = "fake-key"
        with patch("bayreuth_reserve.requests.post") as req, patch("bayreuth_reserve.reserve_attempt") as count:
            req.return_value.status_code = 429
            with self.assertRaisesRegex(ReserveUnavailable, "429"):
                ai.ask("test", {})
            with self.assertRaises(ReserveUnavailable):
                ai.ask("test", {})
            self.assertEqual(count.call_count, 1)
            self.assertEqual(req.call_count, 1)


    def test_shared_duplicate_and_conflict(self):
        from bayreuth_shared import SharedHistory
        import copy
        article={"url":"https://www.bayreuth.de/test","title":"Test","text":"Offizieller Bericht über die Straßenarbeiten in Bayreuth. " * 5}
        post={"event":"Straßenarbeiten in Bayreuth am Montag","title":"Работы","place":"Bayreuth","topic":"roads","paragraphs":["Ремонт дороги."]}
        empty={"version":1,"records":[],"legacy":{"urls":[],"events":[],"fps":[]}}
        sh=SharedHistory.__new__(SharedHistory)
        sh.sha="old"
        sh.read=lambda: copy.deepcopy(empty)
        sh.write=Mock(return_value=True)
        record=sh.reserve(article,post,"editor","old")
        self.assertTrue(record)
        self.assertEqual(sh.write.call_args.args[1],"old")
        empty["records"].append(record)
        self.assertIsNone(sh.reserve(article,post,"scout","old"))
        sh.sha="new"
        self.assertIsNone(sh.reserve({**article,"url":"https://www.bayreuth.de/other"},post,"scout","old"))

    def test_shared_update_and_telegram_permalink(self):
        from bayreuth_shared import telegram_link, update_context, decorate_update, previous_buttons
        link=telegram_link({"message_id":12,"chat":{"username":"bayreuth24_test","id":-10012345}})
        self.assertEqual(link,"https://t.me/bayreuth24_test/12")
        self.assertEqual(telegram_link({"message_id":12,"chat":{"id":-10012345}}),"https://t.me/c/12345/12")
        self.assertEqual(telegram_link({"message_id":12,"chat":{"id":12345}}),"")
        state={"shared_records":[{"id":"old","url":"https://www.bayreuth.de/a","event":"Straßenarbeiten","summary":"До 18 декабря","status":"published","link":link}]}
        article={"url":"https://www.bayreuth.de/b","title":"Neue Meldung","text":"Die Sperrung wird bis zum 21 Dezember verlängert."}
        post={"event":"Straßenarbeiten verlängert"}
        audit={"relation":"update","previous_id":"old","change_quote":"Die Sperrung wird bis zum 21 Dezember verlängert","material_change":"Продление до 21 декабря"}
        self.assertTrue(update_context(state,article,post,audit))
        text=decorate_update("Новость",post)
        self.assertIn(link,text)
        self.assertEqual(text.count(link), 1)
        self.assertEqual(previous_buttons([],text), [])
        buttons = [[{"text": "Первоисточник", "url": article["url"]}]]
        self.assertEqual(previous_buttons(buttons,text), buttons)
        self.assertFalse(update_context(state,article,{}, {**audit,"change_quote":"Diese erfundene Aussage steht nirgendwo"}))
        self.assertFalse(update_context(state,article,{}, {**audit,"previous_id":"unknown"}))



class EditorialHandoffRegression(unittest.TestCase):
    def test_scout_signal_is_claimed_by_editor_only(self):
        import copy
        from unittest.mock import Mock
        from bayreuth_shared import SharedHistory, scan_state
        from science_sources import known_urls, article_fingerprint
        article = {"url": "https://www.bayreuth.de/test-handoff", "title": "Test",
                   "text": "Offizielle Nachricht zu Arbeiten in Bayreuth. " * 8}
        post = {"event": "Straßenarbeiten in Bayreuth", "place": "Bayreuth",
                "topic": "roads", "paragraphs": ["Ремонт."]}
        scout = {"id": "signal", "status": "scout", "owner": "scout",
                 "url": article["url"], "fp": article_fingerprint(article["text"]),
                 "event": post["event"], "title": article["title"]}
        doc = {"version": 1, "records": [scout], "legacy": {}}
        state = {"urls": [], "pending": {}}
        self.assertNotIn(article["url"], known_urls(scan_state(state, doc)))
        self.assertIn(article["url"], known_urls(scan_state(state, doc, owner="scout")))
        shared = SharedHistory.__new__(SharedHistory)
        shared.sha = "base"
        shared.read = lambda: copy.deepcopy(doc)
        shared.write = Mock(return_value=True)
        self.assertIsNone(shared.reserve(article, post, "scout", "base"))
        record = shared.reserve(article, post, "editor", "base")
        self.assertEqual(record["id"], "signal")
        self.assertEqual(record["status"], "reserved")
        self.assertEqual(record["owner"], "editor")
        self.assertEqual(record["scout_origin"]["owner"], "scout")
        committed = shared.write.call_args.args[0]
        self.assertEqual(len(committed["records"]), 1)
        self.assertIn(article["url"], known_urls(scan_state(state, committed)))
        shared.read = lambda: copy.deepcopy(committed)
        self.assertIsNone(shared.reserve(article, post, "editor", "base"))
        shared.write.reset_mock()
        shared.mark("signal", "scout")
        shared.write.assert_not_called()


class DurableDeliveryRegression(unittest.TestCase):
    def test_checkpoint_failure_never_sends_public_message(self):
        import time
        from science_telegram import process_approvals
        draft = {"created": time.time(), "text": "Test", "link": "https://www.bayreuth.de/test"}
        state = {"pending": {"p": draft}, "tg_offset": 0, "urls": [], "titles": [],
                 "events": [], "topics": [], "sources": []}
        tg = Mock()
        tg.call.return_value = [{"update_id": 1, "callback_query": {"from": {"id": 123},
                                "data": "pub:p", "id": "test", "message": {"chat": {"id": 123}}}}]
        with patch("science_telegram.checkpoint_state", side_effect=RuntimeError), patch("science_telegram.save_state"):
            with self.assertRaises(RuntimeError):
                process_approvals(tg, state, "123", "456")
        tg.send.assert_not_called()
        self.assertIn("p", state["pending"])
        self.assertNotIn("delivery_uncertain", draft)
        self.assertTrue(state["approval_inbox"])

    def test_published_message_id_and_link_persisted(self):
        import time
        from science_telegram import process_approvals
        draft = {"created": time.time(), "text": "Test", "link": "https://www.bayreuth.de/test",
                 "edition": "bayreuth24", "shared_id": "p"}
        state = {"pending": {"p": draft}, "tg_offset": 0, "urls": [], "titles": [],
                 "events": [], "topics": [], "sources": []}
        tg, shared = Mock(), Mock()
        tg.call.return_value = [{"update_id": 1, "callback_query": {"from": {"id": 123},
                                "data": "pub:p", "id": "test", "message": {"chat": {"id": 123}}}}]
        tg.send.return_value = {"message_id": 7, "chat": {"username": "test_channel"}}
        with patch("science_telegram.checkpoint_state") as checkpoint, patch("science_telegram.save_state"):
            process_approvals(tg, state, "123", "456", shared)
        self.assertEqual(checkpoint.call_count, 4)
        self.assertNotIn("p", state["pending"])
        self.assertEqual(state["published_messages"]["p"]["link"], "https://t.me/test_channel/7")
        shared.mark.assert_called_once_with("p", "published", "https://t.me/test_channel/7")

    def test_inherited_offset_restarts_at_oldest_unconfirmed_update(self):
        from science_telegram import process_approvals
        tg = Mock()
        tg.call.return_value = []
        with patch("science_telegram.save_state"):
            process_approvals(tg, {"pending": {}, "tg_offset": 462189226}, "123", "456")
        tg.call.assert_called_once_with("getUpdates", offset=0, timeout=0,
                                        allowed_updates=["callback_query"])

    def test_recovered_approval_uses_saved_receipt_without_resending(self):
        from science_telegram import process_approvals
        tg = Mock()
        link = "https://t.me/test_channel/7"
        state = {"pending": {}, "published_messages": {"p": {"link": link}},
                 "approval_inbox": [{"callback_query": {"from": {"id": 123}, "data": "pub:p",
                    "id": "test", "message": {"chat": {"id": 123}, "message_id": 41}}}]}
        with patch("science_telegram.checkpoint_state"), patch("science_telegram.save_state"):
            process_approvals(tg, state, "123", "456")
        tg.send.assert_not_called()
        self.assertNotIn("approval_inbox", state)
        tg.call.assert_any_call("editMessageReplyMarkup", chat_id=123, message_id=41,
            reply_markup={"inline_keyboard": [[{"text": "✅ Опубликовано", "url": link}]]})

    def test_alert_draft_cannot_publish_after_expiry(self):
        import time
        from science_telegram import draft_expired
        now = time.time()
        self.assertTrue(draft_expired({"created": now - 60, "topic": "alert", "alert_expires": now - 1}, now))
        self.assertFalse(draft_expired({"created": now - 60, "topic": "alert", "alert_expires": now + 60}, now))
        self.assertFalse(draft_expired({"created": now - 60, "topic": "alert", "alert_expires": now - 1,
                                        "delivery_uncertain": True}, now))

class ScoutRecoveryRegression(unittest.TestCase):
    def test_only_stale_scout_reservation_is_recoverable(self):
        from bayreuth_shared import scout_handoff
        record = {"owner": "scout", "status": "reserved", "created": 1000}
        self.assertFalse(scout_handoff(record, now=2000))
        self.assertTrue(scout_handoff(record, now=2800))
        self.assertFalse(scout_handoff(dict(record, owner="editor"), now=4000))
        self.assertFalse(scout_handoff(dict(record, status="published"), now=4000))


class TelegramOutcomeRegression(unittest.TestCase):
    def test_server_error_does_not_allow_photo_fallback(self):
        from science_telegram import telegram_result, TelegramDeliveryUnknown, TelegramRejected
        server = Mock(status_code=503)
        server.json.return_value = {"ok": False, "error_code": 503}
        with self.assertRaises(TelegramDeliveryUnknown):
            telegram_result(server, "sendPhoto")
        client = Mock(status_code=400)
        client.json.return_value = {"ok": False, "error_code": 400}
        with self.assertRaises(TelegramRejected):
            telegram_result(client, "sendPhoto")


class FreeRetryRegression(unittest.TestCase):
    def test_bad_json_then_success_counts_both_requests(self):
        from bayreuth_reserve import FreeRouter
        ai = FreeRouter()
        ai.key = "fake"
        bad = Mock(status_code=200)
        bad.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": "not json"}}]}
        good = Mock(status_code=200)
        good.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}]}
        with patch("bayreuth_reserve.requests.post", side_effect=[bad, good]) as req, patch("bayreuth_reserve.reserve_attempt") as count, patch("bayreuth_reserve.time.sleep"):
            self.assertEqual(ai.ask("test", {}), {"ok": True})
            self.assertEqual(req.call_count, 2)
            self.assertEqual(count.call_count, 2)


class PoliceDomainRegression(unittest.TestCase):
    def test_real_rss_host_alias(self):
        from science_sources import canonical_url
        from bayreuth_news import article_path
        raw = "https://polizei.bayern.de/aktuelles/pressemitteilungen/112588/index.html"
        canonical = "https://www.polizei.bayern.de/aktuelles/pressemitteilungen/112588/index.html"
        self.assertEqual(canonical_url(raw), canonical)
        self.assertTrue(article_path("police", raw))
        self.assertFalse(article_path("police", raw.replace("polizei.bayern.de", "polizei.bayern.de.example.org")))


class SharedVersionRegression(unittest.TestCase):
    def test_rejected_update_does_not_block_changed_published_url(self):
        import copy
        from bayreuth_shared import SharedHistory, scan_state
        from science_sources import article_fingerprint, known_urls
        url = "https://www.bayreuth.de/test-version"
        old = {"id": "published", "status": "published", "owner": "editor",
               "url": url, "event": "Straßensperrung Bayreuth", "created": 10,
               "fp": article_fingerprint("alte Nachricht über die Sperrung der Straße in Bayreuth. " * 4), "link": "https://t.me/test_channel/7"}
        rejected = dict(old, id="rejected", status="rejected", previous="published",
                        fp=article_fingerprint("abgelehntes Update über die bereits bekannte Sperrung. " * 4), created=20, link="")
        doc = {"version": 1, "records": [old, rejected], "legacy": {}}
        state = {"urls": [url], "pending": {}}
        self.assertNotIn(url, known_urls(scan_state(state, doc)))
        sh = SharedHistory.__new__(SharedHistory)
        sh.sha = "base"
        sh.read = lambda: copy.deepcopy(doc)
        sh.write = Mock(return_value=True)
        article = {"url": url, "title": "Neue Meldung", "text": "abgelehntes Update über die bereits bekannte Sperrung. " * 4}
        post = {"event": old["event"], "place": "Bayreuth", "topic": "roads",
                "paragraphs": ["Новые сроки"], "shared_previous": "published"}
        self.assertIsNone(sh.reserve(article, post, "editor", "base"))
        article["text"] = "Die Sperrung wird bis zum 21 Dezember verlängert. " * 5
        result = sh.reserve(article, post, "editor", "base")
        self.assertIsNotNone(result)
        self.assertEqual(result["previous"], "published")
        doc["records"].append(dict(rejected, id="pending", status="pending", fp="other"))
        self.assertIn(url, known_urls(scan_state(state, doc)))
        self.assertIsNone(sh.reserve(article, post, "editor", "base"))


class EditorialStatsRegression(unittest.TestCase):
    def tearDown(self):
        import editorial_stats as stats
        stats.ACTIVE = False
        stats.COUNTS.clear()

    def test_outage_is_not_stale_news(self):
        import editorial_stats as stats
        stats.begin()
        stats.count("candidates", 36)
        stats.shortlist("ошибка")
        stats.count("ai_error")
        text = stats.report()
        self.assertIn("Кандидатов после первичного фильтра: 36", text)
        self.assertIn("Ошибка нейросети", text)
        self.assertIn("вывод об актуальности всех кандидатов невозможен", text)
        self.assertNotIn("Редактор: событие неактуально", text)

    def test_completed_shortlist_does_not_invent_reasons(self):
        import editorial_stats as stats
        stats.begin()
        stats.count("candidates", 10)
        stats.shortlist("завершён", 3)
        stats.count("attempted", 2)
        stats.count("audit_stale")
        text = stats.report()
        self.assertIn("Не вошли в отбор (причина не установлена): 7", text)
        self.assertIn("Редактор: событие неактуально: 1", text)
        self.assertIn("Попыток проверки оригиналов: 2", text)

class WebhookApprovalRegression(unittest.TestCase):
    def test_inactive_queue_keeps_polling(self):
        from approval_queue import ApprovalQueue
        tg = Mock()
        tg.call.return_value = {"url": ""}
        with patch("approval_queue.env", side_effect=lambda key: {"APPROVAL_QUEUE_URL":"https://example.workers.dev", "APPROVAL_QUEUE_TOKEN":"x"*32}.get(key,"")):
            self.assertIsNone(ApprovalQueue.active(tg))
            tg.call.assert_called_once_with("getWebhookInfo")

    def test_foreign_webhook_fails_closed(self):
        from approval_queue import ApprovalQueue
        tg = Mock()
        tg.call.return_value = {"url": "https://other.example/telegram"}
        with patch("approval_queue.env", side_effect=lambda key: {"APPROVAL_QUEUE_URL":"https://example.workers.dev", "APPROVAL_QUEUE_TOKEN":"x"*32}.get(key,"")):
            with self.assertRaises(RuntimeError):
                ApprovalQueue.active(tg)

    def test_webhook_queue_replay_does_not_repeat_publication(self):
        import time
        from science_telegram import process_approvals
        draft = {"created": time.time(), "text":"Test", "link":"https://www.bayreuth.de/test",
                 "edition":"bayreuth24", "shared_id":"p"}
        state = {"pending":{"p":draft}, "tg_offset":10, "urls":[], "titles":[],
                 "events":[], "topics":[], "sources":[]}
        queue, tg, shared = Mock(), Mock(), Mock()
        queue.updates.return_value = [{"update_id":100, "callback_query":{"from":{"id":123},
                                       "data":"pub:p", "id":"test", "message":{"chat":{"id":123}}}}]
        tg.send.return_value = {"message_id":7,"chat":{"username":"test_channel"}}
        with patch("approval_queue.ApprovalQueue.active", return_value=queue), patch("science_telegram.checkpoint_state"), patch("science_telegram.save_state"):
            process_approvals(tg,state,"123","456",shared)
            process_approvals(tg,state,"123","456",shared)
        tg.send.assert_called_once()
        self.assertEqual(state["tg_offset"],10)
        self.assertEqual(queue.ack.call_count,2)

    def test_queue_not_acknowledged_if_checkpoint_fails(self):
        from science_telegram import process_approvals
        queue, tg = Mock(), Mock()
        queue.updates.return_value = [{"update_id":100, "callback_query":{"from":{"id":999},"data":"pub:p","id":"test"}}]
        state = {"pending":{}, "tg_offset":0}
        with patch("approval_queue.ApprovalQueue.active",return_value=queue), patch("science_telegram.checkpoint_state",side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                process_approvals(tg,state,"123","456")
        queue.ack.assert_not_called()
        tg.send.assert_not_called()

if __name__ == "__main__":
    unittest.main()

class RegistrationDateRegression(unittest.TestCase):
    def test_expired_range_in_formatted_draft(self):
        from datetime import date
        from registration_dates import expired_registration
        draft = "Регистрация на лагерь с 22 по <b>25 марта 2026 года</b>. Источник (09.12.2026)"
        self.assertTrue(expired_registration(draft, date(2026, 12, 9)))
        self.assertFalse(expired_registration(draft.replace("марта 2026", "марта 2027"), date(2026, 12, 9)))
        self.assertFalse(expired_registration(draft, date(2026, 3, 25)))

class SourceEventYearTests(unittest.TestCase):
    def test_event_year_is_bound_to_source_date(self):
        from registration_dates import check_event_years
        article = {"title": "Anmeldung", "date": "2026-12-09",
                   "text": "In den Osterferien des neuen Jahres vom 22. bis 25. März."}
        self.assertTrue(check_event_years("по 25 марта 2027 года", article))
        self.assertFalse(check_event_years("по 25 марта 2026 года", article))
        article["text"] = "Die Betreuung endet am 25. März 2027. Die Anmeldung begann 2026."
        self.assertFalse(check_event_years("по 25 марта 2026 года", article))
        self.assertTrue(check_event_years("по 25 марта 2027 года", article))

class IndependentReviewerRegression(unittest.TestCase):
    def test_truncated_audit_and_same_writer_retry_cannot_pass(self):
        from bayreuth_reserve import FreeRouter, ReserveUnavailable
        router = FreeRouter()
        router.key = "test"
        router.writer_model = "meta/writer"
        first, retry = Mock(status_code=200), Mock(status_code=200)
        first.json.return_value = {"model": "nvidia/reviewer:free", "choices": [{"finish_reason": "length"}]}
        retry.json.return_value = {"model": "meta/writer:free", "choices": [
            {"finish_reason": "stop", "message": {"content": '{"verdict":"pass"}'}}]}
        with patch("bayreuth_reserve.requests.post", side_effect=[first, retry]) as send, patch("bayreuth_reserve.reserve_attempt"), patch("bayreuth_reserve.time.sleep"):
            with self.assertRaises(ReserveUnavailable):
                router.ask("audit", {"article": {}, "post": {}})
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args.kwargs["json"]["reasoning"], {"enabled": False})

class ResidentServicesSelection(unittest.TestCase):
    def test_empty_shortlist_reads_at_most_two_fresh_unseen_service_originals(self):
        from bayreuth_news import choose, now_local
        ai = Mock()
        ai.ask.return_value = {"picks": []}
        state = {"urls": ["https://www.bayreuth.de/known"], "titles": [], "events": [], "topics": [], "sources": [], "pending": {}}
        today = now_local().date().isoformat()
        def card(slug, title, kind="city", date=today):
            return {"url": "https://www.bayreuth.de/" + slug, "title": title, "kind": kind, "date": date}
        rows = [card("known", "Umleitung"), card("old", "Öffnungszeiten", date="2020-01-01"),
                card("other", "Grußwort"), card("police", "Umleitung", "police"),
                card("village", "Anmeldung", "bindlach"), card("new", "Ferienbetreuung"),
                card("new", "Ferienbetreuung"), card("bus", "Fahrplanwechsel")]
        self.assertEqual([x["title"] for x in choose(ai, rows, state)], ["Ferienbetreuung", "Fahrplanwechsel"])
        self.assertEqual(choose(ai, rows[:4], state), [])


class ExpandedEditorialSelection(unittest.TestCase):
    def test_eight_candidate_limit(self):
        from bayreuth_news import choose
        from unittest.mock import Mock, patch
        ai = Mock()
        ai.ask.return_value = {"picks": [{"id": i, "place": "Bayreuth", "importance": "major"} for i in range(10)]}
        with patch("bayreuth_news.history", return_value={}):
            result = choose(ai, [{"title": str(i)} for i in range(10)], {})
        self.assertEqual(len(result), 8)

    def test_named_rejection_report(self):
        import editorial_stats as stats
        try:
            stats.begin()
            stats.candidate({"title": "Testmeldung Bayreuth"})
            stats.count("article_date")
            self.assertIn("Testmeldung Bayreuth", stats.report())
            self.assertIn("Дата оригинала вне окна свежести", stats.report())
        finally:
            stats.ACTIVE = False


class ScoutHandoffPriority(unittest.TestCase):
    def test_scout_handoff_is_read_even_if_model_omits_it(self):
        from bayreuth_news import choose
        from unittest.mock import Mock, patch
        ai = Mock()
        ai.ask.return_value = {"picks": [{"id": 0, "place": "Bayreuth", "importance": "normal"}]}
        items = [{"title": "City", "url": "https://www.bayreuth.de/city"},
                 {"title": "Accident", "url": "https://www.polizei.bayern.de/test",
                  "scout_handoff": True}]
        state = {"urls": [], "pending": {}}
        with patch("bayreuth_news.history", return_value={}):
            result = choose(ai, items, state)
        self.assertEqual([x["title"] for x in result], ["Accident", "City"])

class AuditRouteTests(unittest.TestCase):
    def test_primary_writer_cannot_review_own_draft(self):
        from science_editor import Gemini
        ai = Gemini(allow_reserve=True)
        with patch.object(ai, "ask_gemini", return_value={"ok": True}) as writer, patch.object(ai.reserve, "ask", return_value={"verdict": "fix"}) as review:
            ai.ask("write", {"article": {}})
            self.assertEqual(ai.ask("audit", {"article": {}, "post": {}})["verdict"], "fix")
            self.assertEqual(writer.call_count, 1)
            review.assert_called_once()

    def test_road_notice_with_current_service_interval(self):
        from bayreuth_news import active_road_notice
        original = "vom 8. bis 10. Dezember 2026 unter Vollsperrung"
        self.assertTrue(active_road_notice(original, dt.date(2026, 12, 10)))
        self.assertFalse(active_road_notice(original, dt.date(2026, 12, 11)))
        self.assertFalse(active_road_notice("Bayreuth, den 03.12.26", dt.date(2026, 12, 10)))

    def test_road_reserve_after_empty_shortlist(self):
        from bayreuth_news import choose
        ai = Mock()
        ai.ask.return_value = {"picks":[]}
        row = {"kind":"road_authority", "title":"Vollsperrung in Weidenberg", "url":"https://www.stbabt.bayern.de/service/medien/pressemitteilungen/2026/92/index.html"}
        with patch("bayreuth_news.history", return_value={}):
            self.assertEqual([x["url"] for x in choose(ai, [row], {"urls": [], "pending": {}})], [row["url"]])

    def test_umlauts_and_street_names_survive_default_http_encoding(self):
        from bayreuth_news import page_html
        page = '<meta charset="utf-8"><h2>Obere Marktstraße – Sicherungsmaßnahmen</h2>'
        response = Mock(content=page.encode(), text=page.encode().decode("latin1"))
        self.assertIn("Marktstraße – Sicherungsmaßnahmen", page_html(response))

    def test_forwarded_button_cannot_publish(self):
        import time
        from science_telegram import process_approvals
        state = {"pending": {"p": {"created": time.time(), "text": "test"}}, "tg_offset": 0}
        queue, tg = Mock(), Mock()
        queue.updates.return_value = [{"update_id": 1, "callback_query": {"from": {"id": 123}, "message": {"chat": {"id": 456}}, "data": "pub:p"}}]
        with patch("approval_queue.ApprovalQueue.active", return_value=queue), patch("science_telegram.checkpoint_state"), patch("science_telegram.save_state"):
            process_approvals(tg, state, "123", "channel")
        tg.send.assert_not_called()
        self.assertIn("p", state["pending"])

    def test_oversize_caption_is_rewritten_and_reviewed_again(self):
        import bayreuth_news as news
        ai = Mock()
        audit = {"verdict":"pass", "local":True, "current":True, "duplicate":False, "issues":[]}
        ai.ask.side_effect = [{"ok":True}, audit, {"ok":True}, audit]
        with patch.object(news, "local_issues", return_value=[]), patch.object(news, "history", return_value={}), patch("bayreuth_shared.update_context", return_value=True), patch.object(news, "publication_text", side_effect=["я" * 1025, "я" * 1024]):
            self.assertIsNotNone(news.prepare_local(ai, {}, {"shared_records":[]}))
        self.assertEqual(ai.ask.call_count, 4)


class CompactAuditRoutingTests(unittest.TestCase):
    def test_truncated_audit_retries_explicit_independent_route(self):
        from bayreuth_reserve import FreeRouter
        from unittest.mock import Mock, patch
        router = FreeRouter()
        router.key = "test"
        router.writer_model = "google/gemini-3.5-flash-lite"
        first, second = Mock(status_code=200), Mock(status_code=200)
        first.json.return_value = {"model": "nvidia/nemotron-3.5-super-vl:free", "choices": [{"finish_reason": "length"}]}
        second.json.return_value = {"model": "meta/muse-ember-1.1:free", "choices": [
            {"finish_reason": "stop", "message": {"content": '{"verdict":"pass"}'}}]}
        with patch("bayreuth_reserve.requests.post", side_effect=[first, second]) as send, patch("bayreuth_reserve.reserve_attempt"), patch("bayreuth_reserve.time.sleep"):
            self.assertEqual(router.ask("audit", {"article": {"text": "original"}, "post": {}})["verdict"], "pass")
            a, b = [call.kwargs["json"] for call in send.call_args_list]
            self.assertEqual(a["model"], "nvidia/nemotron-3.5-super-vl:free")
            self.assertEqual(b["model"], "meta/muse-ember-1.1:free")
            self.assertEqual(a["reasoning"], {"enabled": False})
            self.assertEqual(b["reasoning"], {"enabled": False})
            self.assertEqual((a["max_tokens"], b["max_tokens"]), (8192, 8192))
            self.assertEqual(b["provider"]["max_price"], {"prompt": 0, "completion": 0})
            self.assertIn("original", b["messages"][1]["content"])

    def test_meta_writer_not_selected_for_review(self):
        from bayreuth_reserve import FreeRouter
        from unittest.mock import Mock, patch
        router = FreeRouter()
        router.key = "test"
        router.writer_model = "meta/muse-ember-1.1"
        response = Mock(status_code=200)
        response.json.return_value = {"model": "nvidia/nemotron-3.5-super-vl:free", "choices": [
            {"finish_reason": "stop", "message": {"content": '{"verdict":"pass"}'}}]}
        with patch("bayreuth_reserve.requests.post", return_value=response) as send, patch("bayreuth_reserve.reserve_attempt"):
            router.ask("audit", {"article": {}, "post": {}})
            self.assertEqual(send.call_args.kwargs["json"]["model"], "nvidia/nemotron-3.5-super-vl:free")


class RoadAddressAndTimingRegression(unittest.TestCase):
    def setUp(self):
        self.article = {**ARTICLE, "kind": "road_authority",
                        "title": "Staatsstraße 2463: Vollsperrung in Weidenberg",
                        "text": ("Sicherungsmaßnahmen vom 8. bis 10. Dezember 2026 "
                                 "im Bereich der Oberen Marktstraße 2 in Weidenberg unter Vollsperrung."),
                        "date": "2026-12-03"}
        self.post = {**POST, "title": "Перекрытие дороги в Вайденберге",
                     "place": "Weidenberg", "place_quote": "in Weidenberg",
                     "paragraphs": ["С 8 по 10 декабря вводится полное перекрытие дороги.",
                                    "Адрес: Obere Marktstraße 2, Weidenberg"],
                     "streets": []}

    def test_declined_german_address_without_model_streets(self):
        from bayreuth_news import street_links, render_local
        from science_telegram import public_buttons
        from urllib.parse import parse_qs, urlsplit
        links = street_links(self.post, self.article)
        url = links["Obere Marktstraße 2"]
        self.assertEqual(parse_qs(urlsplit(url).query)["query"],
                         ["Obere Marktstraße 2, Weidenberg, Bayern, Deutschland"])
        buttons = public_buttons(render_local(self.post, self.article), self.article["url"])
        self.assertIn({"text": "На карте", "url": url}, buttons[0])

    def test_no_invented_address_or_private_location(self):
        from bayreuth_news import official_road_address
        for article, post in [
            (self.article, {**self.post, "place": "Bindlach", "paragraphs": ["Адрес: Obere Marktstraße 2"]}),
            (self.article, {**self.post, "paragraphs": ["Адрес: Obere Marktstraße 9"]}),
            (self.article, {**self.post, "topic": "police"}),
            ({**self.article, "text": self.article["text"].replace("2 in", "2–4 in")}, self.post),
            ({**self.article, "text": self.article["text"] + " Obere Marktstraße 4"}, self.post),
            ({**self.article, "kind": "police"}, self.post),
        ]:
            self.assertIsNone(official_road_address(post, article))

    def test_main_address_button_with_detour(self):
        from science_telegram import public_buttons
        address = "https://www.google.com/maps/search/?api=1&amp;query=Main"
        detour = "https://www.google.com/maps/search/?api=1&amp;query=Detour"
        text = f'📍 <a href="{address}">Main</a>\n\nОбъезд: <a href="{detour}">Detour</a>'
        self.assertEqual(public_buttons(text, self.article["url"])[0][1]["url"],
                         address.replace("&amp;", "&"))

    def test_road_timing_and_expiry(self):
        from bayreuth_news import road_temporal_issue, road_expiry, TZ
        from science_telegram import draft_expired
        self.assertIsNone(road_temporal_issue(self.post, self.article, dt.date(2026, 12, 7)))
        self.assertIsNotNone(road_temporal_issue(self.post, self.article, dt.date(2026, 12, 10)))
        current = {**self.post, "paragraphs": ["По графику перекрытие действует по 10 декабря включительно."]}
        self.assertIsNone(road_temporal_issue(current, self.article, dt.date(2026, 12, 10)))
        self.assertIsNotNone(road_temporal_issue(current, self.article, dt.date(2026, 12, 11)))
        expiry = road_expiry(self.article, self.post)
        self.assertEqual(dt.datetime.fromtimestamp(expiry, TZ).isoformat(), "2026-12-11T00:00:00+01:00")
        draft = {"topic": "roads", "created": expiry - 3600, "road_expires": expiry}
        self.assertFalse(draft_expired(draft, expiry - 1))
        self.assertTrue(draft_expired(draft, expiry))
        self.assertFalse(draft_expired({**draft, "delivery_uncertain": True}, expiry))


class CriticalCoverageTests(unittest.TestCase):
    def setUp(self):
        import datetime as dt
        from bayreuth_news import TZ
        self.now = dt.datetime(2026, 12, 10, 15, 35, tzinfo=TZ)
        self.url = "https://www.presseportal.de/blaulicht/pm/64017/9999999"
        self.row = {"url": self.url, "kind": "federal_police",
                    "source": "Bundespolizei", "title": "Person vom Zug erfasst in Bayreuth",
                    "summary": "Bahnunfall in Bayreuth", "date": "2026-12-10"}

    def test_railway_lead_bypasses_ai_shortlist(self):
        from bayreuth_news import choose
        from unittest.mock import Mock
        ai = Mock()
        routine = {"title": "Fahrplanwechsel in Bayreuth"}
        self.assertEqual(choose(ai, [routine, self.row], {})[0]["url"], self.url)
        ai.ask.assert_not_called()

    def test_local_geography_is_only_a_lead(self):
        from bayreuth_coverage import priority_signal
        from bayreuth_news import PLACES
        for title in ("Personenschaden in Bayreuth", "Person von einem Zug erfasst in Bayreuth",
                      "Schwerer Verkehrsunfall in Bindlach", "Großbrand in Bayreuth",
                      "Winterglätte sorgt für zahlreiche Verkehrsunfälle", "Tödlicher Unfall in Bayreuth"):
            row = {**self.row, "title": title, "summary": "Bei Bindlach auf der A9" if "Winterglätte" in title else ""}
            self.assertTrue(priority_signal(row, PLACES), title)
        for title in ("Person vom Zug erfasst in Hamburg", "Einsatzübung: Großbrand in Bayreuth",
                      "Fahrplanwechsel in Bayreuth", "Bahnunfall in Bayreuthhausen"):
            self.assertFalse(priority_signal({**self.row, "title": title, "summary": ""}, PLACES), title)

    def test_federal_source_listing_dedup_date_and_path(self):
        from bayreuth_news import PLACES, clean, canonical_url, parse_date
        from bayreuth_coverage import federal_rows, FEDERAL_LIST, federal_article
        markup = f'''
        <section>
        <article><time datetime="2026-12-10T12:09:00+01:00">10.12.2026</time>
        <h3><a href="{self.url}">Person vom Zug erfasst in Bayreuth</a></h3></article>
        <article><time datetime="2026-12-10">10.12.2026</time>
        <h3><a href="{self.url}">Person vom Zug erfasst in Bayreuth</a></h3></article>
        <article><time datetime="2026-12-10">10.12.2026</time>
        <h3><a href="/blaulicht/pm/64017/9999998">Personenschaden in München</a></h3></article>
        <article><time datetime="2026-03-12">12.03.2026</time>
        <h3><a href="/blaulicht/pm/64017/6234219">Kollision von zwei Personenzügen in Bayreuth</a></h3></article>
        <article><h3><a href="https://example.org/blaulicht/pm/64017/9999997">Zugunfall Bayreuth</a></h3></article>
        </section>'''
        rows = federal_rows(markup, FEDERAL_LIST, self.now.date(), PLACES, clean, canonical_url, parse_date, set())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["url"], self.url)
        self.assertEqual(rows[0]["date"], "2026-12-10")
        self.assertTrue(federal_article(self.url))
        self.assertFalse(federal_article(self.url.replace("www.presseportal.de", "www.presseportal.de.example.org")))
        self.assertFalse(federal_article(self.url.replace("/64017/", "/12345/")))

    def test_queue_survives_disappearing_listing_and_cooldown(self):
        import datetime as dt
        from bayreuth_news import PLACES, article_path
        from bayreuth_coverage import retain_signals, note_attempt
        state = {}
        def retained(rows, now, known=set()):
            return retain_signals(rows, state, known, PLACES, article_path, now)
        self.assertEqual(retained([self.row], self.now)[0]["url"], self.url)
        note_attempt(state, self.row, self.now)
        self.assertEqual(retained([], self.now + dt.timedelta(minutes=45)), [])
        self.assertEqual(retained([], self.now + dt.timedelta(minutes=91))[0]["url"], self.url)
        self.assertEqual(retained([], self.now + dt.timedelta(minutes=92), {self.url}), [])
        self.assertEqual(state["coverage_queue"], {})

    def test_old_railway_accident_cannot_return_from_queue(self):
        import datetime as dt
        from bayreuth_news import PLACES, article_path
        from bayreuth_coverage import retain_signals
        state = {}
        retain_signals([self.row], state, set(), PLACES, article_path, self.now)
        self.assertEqual(retain_signals([], state, set(), PLACES, article_path,
                        self.now + dt.timedelta(days=3)), [])

    def test_rss_serious_local_lead_not_hidden_behind_twelve_cards(self):
        from bayreuth_news import police_feed_rows
        ordinary = "".join(f"<item><title>Meldung in Bayreuth {i}</title><link>https://www.polizei.bayern.de/aktuelles/pressemitteilungen/{10000+i}/index.html</link><pubDate>Thu, 10 Dec 2026 12:00:00 GMT</pubDate></item>" for i in range(19))
        critical = '<item><title>Winterglätte sorgt für zahlreiche Verkehrsunfälle in Oberfranken</title><link>https://www.polizei.bayern.de/aktuelles/pressemitteilungen/112676/index.html</link><description>Bei Bindlach auf der A9.</description><pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate></item>'
        feed = ('<rss version="2.0"><channel><title>Polizei</title>'+ordinary+critical+'</channel></rss>').encode()
        rows = police_feed_rows(feed, "Polizei", "https://www.polizei.bayern.de/rss/polizeiprasidium-oberfranken.xml", self.now.date(), set())
        self.assertIn("112676", rows[0]["url"])

    def test_fatal_railway_lead_precedes_regional_ice_report(self):
        from bayreuth_coverage import first_critical
        from bayreuth_news import PLACES
        ice = {**self.row, "url": "https://www.polizei.bayern.de/aktuelles/pressemitteilungen/112676/index.html",
               "title": "Winterglätte sorgt für zahlreiche Verkehrsunfälle in Oberfranken",
               "summary": "Bei Bindlach auf der A9", "date": "2026-12-10"}
        self.assertEqual(first_critical([ice, self.row], PLACES)[0]["url"], self.url)

    def test_generic_regional_headline_finds_bindlach_in_original(self):
        from bayreuth_coverage import enrich_regional_signals, first_critical
        from bayreuth_news import PLACES
        from unittest.mock import Mock
        row = {"url":"https://www.polizei.bayern.de/aktuelles/pressemitteilungen/112676/index.html",
               "kind":"police", "source":"Polizei Oberfranken RSS",
               "title":"Winterglätte sorgt für zahlreiche Verkehrsunfälle in Oberfranken",
               "summary":"Eis und gefrierende Nässe.", "date":"2026-12-09"}
        loader = Mock(return_value={"text":"Bei Bindlach verlor der Fahrer die Kontrolle über seinen Sattelzug."})
        result = enrich_regional_signals([row], PLACES, loader, Mock())
        self.assertIn("Bindlach", result[0]["summary"])
        self.assertEqual(first_critical(result, PLACES)[0]["url"], row["url"])
        loader.assert_called_once()

    def test_headline_variants_and_retried_fatal_signal(self):
        from bayreuth_coverage import priority_signal, first_critical, signal_level
        from bayreuth_news import PLACES
        for title in ("Bayreuth: Zug überfährt einen Mann",
                      "Frau von Zug erfasst in Bayreuth",
                      "Regionalzug erfasst Person bei Bayreuth",
                      "Bahnbetriebsunfall in Bayreuth",
                      "Mann kam ums Leben in Bayreuth"):
            row = {**self.row, "title": title, "summary": ""}
            self.assertTrue(priority_signal(row, PLACES), title)
            self.assertEqual(signal_level(row), 2, title)
        for title in ("Bahn erfasst neue Fahrgastzahlen in Bayreuth",
                      "Bahnbetriebsunfall in Hamburg",
                      "Einsatzübung: Zug überfährt einen Mann in Bayreuth"):
            self.assertFalse(priority_signal({**self.row, "title": title, "summary": ""}, PLACES), title)
        fatal = {**self.row, "title": "Zug überfährt einen Mann in Bayreuth",
                 "summary": "", "coverage_attempt": 123}
        ice = {**self.row, "url": "https://example.org/ice", "title": "Winterglätte in Bindlach",
               "summary": "", "date": "2026-12-10"}
        self.assertEqual(first_critical([ice, fatal], PLACES)[0]["url"], fatal["url"])


class LocalMediaRSSTests(unittest.TestCase):
    def test_media_feed_requires_local_fresh_dated_allowed_link(self):
        import datetime as dt
        from bayreuth_news import media_feed_rows, article_path
        base = "https://www.wiesentbote.de/2026/12/10/"
        def item(title, url, date):
            return f"<item><title>{title}</title><link>{url}</link><pubDate>{date}</pubDate><description>Hinweise zur Lage.</description></item>"
        date = "Thu, 10 Dec 2026 12:00:00 GMT"
        content = ("<rss version='2.0'><channel><title>Regional</title>" +
                   item("Zugunfall in Bayreuth", base+"zug/", date) +
                   item("Zugunfall in Bayreuth", base+"zug/", date) +
                   item("Zugunfall in München", base+"fern/", date) +
                   item("Zugunfall in Bayreuth", "https://example.org/2026/12/10/zug/", date) +
                   item("Zugunfall in Bayreuth", base+"alt/", "Thu, 03 Dec 2026 12:00:00 GMT") +
                   "</channel></rss>").encode()
        rows = media_feed_rows(content, dt.date(2026, 12, 10), set())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "media_rss")
        self.assertEqual(rows[0]["date"], "2026-12-10")
        self.assertFalse(article_path("media_rss", "https://www.wiesentbote.de.example.org/2026/12/10/zug/"))
        self.assertEqual(media_feed_rows(content, dt.date(2026, 12, 10), {rows[0]["url"]}), [])
