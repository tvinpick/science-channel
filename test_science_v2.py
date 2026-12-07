"""Offline regression tests: no network or publication."""
import copy
import unittest
from unittest.mock import patch

from science_editor import draft_issues, editorial_score, prepare, supported_quotes, topic_style
from science_sources import Article, Candidate, canonical_url, enough_text, history, remember, similar_title
from science_telegram import Telegram, render


SOURCE = (
    "This fictional laboratory example is not a real scientific discovery. "
    "Researchers measured changes in colour under controlled laboratory conditions. "
    "They compared observations with a separate control group. "
    "The method recorded the colour of the material, not its chemical composition. "
)
FACTS = [
    {"claim": "Измеряли изменение окраски", "quote": "Researchers measured changes in colour"},
    {"claim": "Сравнивали с контрольной группой", "quote": "They compared observations with a separate control group"},
    {"claim": "Не измеряли химический состав", "quote": "not its chemical composition"},
]


def draft():
    return {
        "title": "Что именно измеряли в лабораторном образце?",
        "paragraphs": [
            "В этом вымышленном лабораторном примере внимание исследователей было направлено на окраску материала. "
            "Они измеряли её изменения в контролируемых лабораторных условиях.",
            "Затем наблюдения сравнивали с результатами отдельной контрольной группы. Это описание сравнения "
            "экспериментальных наблюдений с контрольными.",
            "Метод регистрировал цвет, а не химический состав материала. Поэтому в данном примере речь идёт "
            "именно о визуальном свойстве образца, а не об изменениях его химического состава.",
        ],
        "ending": "",
        "claims": copy.deepcopy(FACTS),
    }


def state():
    return {"urls": [], "titles": [], "events": [], "topics": [], "sources": [], "pending": {}, "tg_offset": 0}


class FakeAI:
    def __init__(self, verdict):
        self.responses = iter([
            {"ok": True, "event": "Вымышленный эксперимент с окраской", "central": "Измеряли цвет",
             "facts": FACTS, "topic": "science"},
            draft(), verdict, draft(), verdict,
        ])

    def ask(self, *args, **kwargs):
        return next(self.responses)


class TestScienceV2(unittest.TestCase):
    def test_canonical_url(self):
        self.assertEqual(canonical_url("https://example.org/article/?utm_source=rss&x=3#section"),
                         "https://example.org/article?x=3")

    def test_title_duplicate(self):
        self.assertTrue(similar_title("Новое открытие на Луне", "Новое открытие на Луне!"))
        self.assertFalse(similar_title("Лава на Луне", "Бактерии в океане"))

    def test_history_includes_pending(self):
        s = state()
        s["pending"]["x"] = {"title": "Предыдущая новость", "event": "Событие"}
        self.assertIn("Предыдущая новость", history(s)["titles"])
        self.assertIn("Событие", history(s)["events"])

    def test_remember_preserves_event(self):
        s = state()
        remember(s, {"link": "https://example.org/news", "title": "Заголовок",
                     "event": "Событие"})
        self.assertIn("Событие", s["events"])
        self.assertIn("https://example.org/news", s["urls"])

    def test_short_source_is_not_accepted(self):
        self.assertFalse(enough_text("Короткая аннотация"))

    def test_quotes_require_exact_source(self):
        self.assertTrue(supported_quotes(FACTS, SOURCE, minimum=3))
        self.assertFalse(supported_quotes([{"claim": "Факт", "quote": "This was invented by the model"}], SOURCE))

    def test_valid_draft(self):
        self.assertEqual(draft_issues(draft(), SOURCE), [])

    def test_media_promise_rejected(self):
        post = draft()
        post["title"] = "Редкие кадры лабораторного эксперимента"
        self.assertTrue(any("визуальный" in x for x in draft_issues(post, SOURCE)))

    def test_repeated_paragraph_rejected(self):
        post = draft()
        post["paragraphs"][1] = post["paragraphs"][0]
        self.assertTrue(any("Повтор" in x for x in draft_issues(post, SOURCE)))

    def test_invented_number_rejected(self):
        post = draft()
        post["paragraphs"][0] += " Измерили 1234 образца."
        self.assertIn("Числа, отсутствующие в источнике", draft_issues(post, SOURCE))

    def test_topic_emoji(self):
        self.assertEqual(topic_style("saturn", "Пещеры Луны")[0], "🌕")

    def test_preview_disabled(self):
        tg = Telegram()
        with patch.object(tg, "call") as call:
            tg.send("admin", "Текст")
        self.assertEqual(call.call_args.kwargs["link_preview_options"], {"is_disabled": True})

    def test_render_escapes_text(self):
        a = Article(Candidate("Science & Test", "https://example.org", "title", ""),
                    SOURCE, "https://example.org")
        post = {**draft(), "topic": "moon"}
        rendered = render(post, a)
        self.assertTrue(rendered.startswith("🌕 <b>"))
        self.assertIn("Science &amp; Test", rendered)

    def test_high_total_does_not_override_low_clarity(self):
        self.assertIsNone(editorial_score({"ratings": {
            "accuracy": 20, "clarity": 10, "interest": 20, "substance": 20, "style": 20}}))

    def test_rubric_requires_all_criteria(self):
        self.assertIsNone(editorial_score({"score": 100}))
        self.assertEqual(editorial_score({"ratings": {
            "accuracy": 18, "clarity": 18, "interest": 18, "substance": 18, "style": 18}}), 90)

    def test_audit_rejects_missing_result(self):
        a = Article(Candidate("Test", "https://example.org", "title", ""),
                    SOURCE, "https://example.org")
        self.assertIsNone(prepare(FakeAI({"verdict": "pass", "ratings": {"accuracy": 18, "clarity": 18, "interest": 18, "substance": 18, "style": 18}, "central_present": False,
                                         "duplicate": False, "issues": []}), a, state()))

    def test_audit_accepts_explicit_pass(self):
        a = Article(Candidate("Test", "https://example.org", "title", ""),
                    SOURCE, "https://example.org")
        result = prepare(FakeAI({"verdict": "pass", "ratings": {"accuracy": 18, "clarity": 18, "interest": 18, "substance": 18, "style": 18}, "central_present": True,
                                 "duplicate": False, "issues": []}), a, state())
        self.assertEqual(result["score"], 90)


if __name__ == "__main__":
    unittest.main()
