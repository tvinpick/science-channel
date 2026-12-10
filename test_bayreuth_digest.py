import datetime as dt
import io
import unittest
from unittest.mock import patch, Mock

from PIL import Image
from bayreuth_digest import TZ, due, window, event_time, build, send_due
from bayreuth_cards import render_card
from bayreuth_live_traffic import nearby, parse
from science_telegram import visible_length


def at(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=TZ)


def row(identifier, text, created=None, **extra):
    return {"id": identifier, "url": "https://www.polizei.bayern.de/" + identifier,
            "event": "event " + identifier, "topic": "police", "status": "published",
            "created": (created or at(10, 7)).timestamp(), "summary": text, **extra}


class TestDigests(unittest.TestCase):
    def test_schedule_and_period(self):
        self.assertIsNone(due(at(10, 7, 14)))
        self.assertEqual(due(at(10, 7, 15)), "night")
        self.assertIsNone(due(at(10, 11)))
        self.assertEqual(due(at(10, 21, 30)), "day")
        self.assertEqual(window("night", at(10, 8)), (at(9, 22), at(10, 6)))

    def test_explicit_event_not_publication(self):
        self.assertEqual(event_time(row("a", "9 декабря 2026 года в 23:40 произошло ДТП.")),
                         at(9, 23, 40))
        self.assertIsNone(event_time(row("b", "10 декабря 2026 года в 05:10 полиция сообщила о ДТП.")))
        self.assertIsNone(event_time(row("c", "Вчера произошло ДТП.")))
        self.assertIsNone(event_time(row("d", "10 декабря 2026 года в 04:10 произошло два ДТП.")))

    def test_night_counts_updates_and_old_incidents(self):
        rows = [row("a", "9 декабря 2026 года в 23:40 произошло ДТП."),
                row("update", "9 декабря 2026 года в 23:40 произошло ДТП.",
                    created=at(10, 7, 10), previous="a"),
                row("old", "9 декабря 2026 года в 06:30 произошло ДТП."),
                row("unknown", "Время ДТП не уточнено.")]
        text, image = build("night", at(10, 7, 20), rows)
        self.assertEqual(image["digest_counts"]["ДТП"], 1)
        self.assertIn("Пожары — нет подтверждённых сообщений", text)
        self.assertIn("время события не уточнено", text)
        self.assertNotIn("06:30 произошло", text)
        self.assertLessEqual(visible_length(text), 1024)
        self.assertEqual(Image.open(io.BytesIO(render_card(image))).size, (1000, 500))

    def test_day_caption_limit_and_card(self):
        rows = [row(str(i), "Проверенный материал " + ("сведения " * 60),
                    created=at(10, 18)) for i in range(10)]
        text, image = build("day", at(10, 21, 45), rows)
        self.assertLessEqual(visible_length(text), 1024)
        self.assertEqual(Image.open(io.BytesIO(render_card(image))).size, (1000, 500))

    def test_notice_not_incident(self):
        stamp = at(10, 2).timestamp()
        text, image = build("night", at(10, 8), [], {"digest_traffic": {
            "a": {"samples": [stamp, stamp + 100]}, "b": {"samples": [at(9, 18).timestamp()]}}})
        self.assertIn("A9/A70: дорожные сообщения — 1", text)
        self.assertEqual(image["digest_counts"]["ДТП"], 0)

    def test_outbox_once_and_private_only(self):
        state = {"pending": {}}
        tg, shared = Mock(), Mock()
        shared.read.return_value = {"records": []}
        tg.photo.return_value = {"message_id": 1}
        with patch("bayreuth_digest.checkpoint_state"):
            self.assertTrue(send_due(tg, state, "admin", shared, at(10, 8)))
            self.assertFalse(send_due(tg, state, "admin", shared, at(10, 8, 45)))
        tg.photo.assert_called_once()
        self.assertEqual(tg.photo.call_args.args[0], "admin")

    def test_late_police_report_after_first_edition(self):
        state = {"pending": {}}
        tg, shared = Mock(), Mock()
        shared.read.return_value = {"records": []}
        tg.photo.return_value = {"message_id": 1}
        with patch("bayreuth_digest.checkpoint_state"):
            send_due(tg, state, "admin", shared, at(10, 8))
            shared.read.return_value = {"records": [row("late", "9 декабря 2026 года в 23:40 произошло ДТП.", created=at(10, 9))]}
            self.assertTrue(send_due(tg, state, "admin", shared, at(10, 9, 15)))
            self.assertFalse(send_due(tg, state, "admin", shared, at(10, 10)))
        tg.photo.assert_called_once()
        tg.send.assert_called_once()
        self.assertEqual(tg.send.call_args.args[0], "admin")

    def test_traffic_geo(self):
        self.assertTrue(nearby({"lat":49.95,"long":11.57}))
        self.assertFalse(nearby({"lat":48.13,"long":11.57}))
        self.assertFalse(nearby({"lat":"nan","long":11.57}))
        payload = {"warning":[{"identifier":"a","coordinate":{"lat":49.95,"long":11.57}},
                              {"identifier":"b","coordinate":{"lat":48.13,"long":11.57}},
                              {"identifier":"c","coordinate":{"lat":49.95,"long":11.57},"future":True}]}
        self.assertEqual(len(parse(payload, "A9", "warning", at(10, 2).timestamp())),1)
