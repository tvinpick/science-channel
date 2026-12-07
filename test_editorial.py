"""Regression tests for the editorial pipeline. No Telegram/Gemini calls."""
import unittest
from unittest.mock import patch

import main


SOURCE = (
    "This is a fictional example used for automated tests. "
    "The researchers recorded changes in the colour of the samples under controlled "
    "laboratory conditions. They compared the observations with a separate control group."
)


def sample_post():
    return {
        "title": "Что можно увидеть в лабораторном образце?",
        "hook": "Даже изменение цвета может стать поводом для отдельного наблюдения.",
        "body": (
            "В этом примере исследователи следили за образцами в контролируемых "
            "лабораторных условиях и записывали изменения окраски. Предметом "
            "наблюдения был именно цвет исследуемого материала.\n\n"
            "Полученные наблюдения сопоставлялись с отдельной контрольной группой. "
            "Так в описании эксперимента различаются исследуемые образцы и образцы, "
            "с которыми их сравнивали. Это тестовый пример, а не научная новость."
        ),
        "wow": "",
        "emoji": "🔬",
        "hashtags": [],
        "claims": [
            {
                "claim": "Исследователи наблюдали изменение цвета образцов",
                "evidence": "The researchers recorded changes in the colour of the samples",
            }
        ],
    }


class EditorialTests(unittest.TestCase):
    def test_prompts_format(self):
        main.RANK_PROMPT.format(items="", recent="", recent_sources="", recent_titles="")
        main.WRITE_PROMPT.format(source="", title="", text="", fix="", emojis="", tags="")
        main.CHECK_PROMPT.format(text="", post="", history="", title="")

    def test_valid_structure(self):
        self.assertEqual(main.code_checks(sample_post(), SOURCE), [])

    def test_duplicate_between_hook_and_body(self):
        post = sample_post()
        post["hook"] = post["body"].split(".")[0] + "."
        self.assertTrue(any("повтор" in issue["problem"]
                            for issue in main.code_checks(post, SOURCE)))

    def test_missing_evidence(self):
        post = sample_post()
        post["claims"] = []
        self.assertTrue(main.code_checks(post, SOURCE))

    def test_invented_evidence(self):
        post = sample_post()
        post["claims"][0]["evidence"] = "This quote was not in the original article"
        self.assertTrue(main.code_checks(post, SOURCE))

    def test_explicit_approval_required(self):
        item = {"source": "Test", "title": "Example"}
        with patch.object(main, "gemini", side_effect=[
            sample_post(), {"verdict": "fix", "issues": []},
            sample_post(), {"verdict": "fix", "issues": []},
        ]):
            self.assertIsNone(main.make_post(item, SOURCE, {}))

    def test_accept_when_both_checks_pass(self):
        item = {"source": "Test", "title": "Example"}
        with patch.object(main, "gemini", side_effect=[
            sample_post(), {"verdict": "pass", "issues": []},
        ]):
            self.assertEqual(main.make_post(item, SOURCE, {}), sample_post())

    def test_misleading_media_headline(self):
        post = sample_post()
        post["title"] = "Редкие кадры удильщика"
        self.assertTrue(any("кадры" in issue["problem"]
                            for issue in main.code_checks(post, SOURCE)))

    def test_pending_titles_are_in_history(self):
        state = {"titles": ["Old title"], "pending": {"1": {"title": "Pending title"}}}
        self.assertEqual(main.recent_titles(state), ["Old title", "Pending title"])

    def test_moon_emoji(self):
        self.assertEqual(main.select_emoji({"title": "Пещеры Луны", "emoji": "🪐"},
                                          {"title": "Lunar lava tubes"}), "🌕")

    def test_no_link_preview(self):
        with patch.object(main, "tg") as send:
            main.send_post("test", "Text", "https://example.org")
        self.assertEqual(send.call_args.kwargs["link_preview_options"], {"is_disabled": True})

    def test_writer_can_skip(self):
        item = {"source": "Test", "title": "Example"}
        with patch.object(main, "gemini", return_value={"skip": True, "reason": "Недостаточно данных"}):
            self.assertIsNone(main.make_post(item, SOURCE, {}))


if __name__ == "__main__":
    unittest.main()
