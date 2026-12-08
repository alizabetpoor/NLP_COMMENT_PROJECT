from pathlib import Path
import tempfile
import unittest

from cleaning.finglish_matcher import FinglishLexicon
from cleaning.sentence_filter import count_sentences, is_within_sentence_limit
from cleaning.pipeline import evaluate_comment


class SentenceFilterTests(unittest.TestCase):
    def test_one_sentence_without_punctuation(self):
        self.assertEqual(count_sentences("این فیلم خیلی خوب بود"), 1)

    def test_two_sentences_persian_marks(self):
        self.assertEqual(count_sentences("این فیلم خوب بود. داستانش عالی بود!"), 2)

    def test_persian_question_mark(self):
        self.assertEqual(count_sentences("فیلم کی میاد؟ خیلی منتظرشم."), 2)

    def test_decimal_does_not_split(self):
        self.assertEqual(count_sentences("امتیازش 8.5 بود"), 1)

    def test_domain_does_not_split(self):
        self.assertEqual(count_sentences("این سایت imdb.com عالیه."), 1)

    def test_persian_semicolon_counts_as_boundary(self):
        self.assertEqual(count_sentences("جمله اول؛ جمله دوم"), 2)

    def test_newline_can_split(self):
        self.assertEqual(count_sentences("جمله اول\nجمله دوم", True), 2)
        self.assertEqual(count_sentences("جمله اول\nجمله دوم", False), 1)

    def test_configurable_limit(self):
        text = "جمله اول. جمله دوم. جمله سوم."
        self.assertFalse(is_within_sentence_limit(text, 1))
        self.assertTrue(is_within_sentence_limit(text, 3))


class FinglishMatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.lexicon_path = Path(self.temp_dir.name) / "words.txt"
        self.lexicon_path.write_text(
            "اسپویل\nاسپویلر\nپلات تویست\nوی اف ایکس\nفیل کردن\n#کامنت\n",
            encoding="utf-8",
        )
        self.lexicon = FinglishLexicon.load(self.lexicon_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_exact_word(self):
        self.assertTrue(self.lexicon.has_match("این فیلم اسپویل داشت"))

    def test_attached_persian_suffix(self):
        self.assertTrue(self.lexicon.has_match("اسپویلرها رو دوست ندارم"))

    def test_phrase(self):
        self.assertTrue(self.lexicon.has_match("پلات‌تویست خوبی داشت"))

    def test_arabic_letter_variants(self):
        # Arabic Yeh/Kaf and Persian Yeh/Kaf are normalized for matching.
        self.assertTrue(self.lexicon.has_match("اسپويل عالی بود"))

    def test_latin_only_word_not_matched(self):
        self.assertFalse(self.lexicon.has_match("این movie عالی بود"))

    def test_comment_without_lexicon_entry(self):
        self.assertFalse(self.lexicon.has_match("این فیلم خیلی خوب بود"))

    def test_film_is_not_misread_as_finglish(self):
        # The Persian word "فیلم" must not match "فیل" via suffix stripping.
        self.assertFalse(self.lexicon.has_match("این فیلم واقعاً خوب بود"))

    def test_phrase_does_not_match_inside_a_larger_word(self):
        self.assertFalse(self.lexicon.has_match("فیلم خیلی خوب بود"))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        path = Path(self.temp_dir.name) / "words.txt"
        path.write_text("اسپویل\n", encoding="utf-8")
        self.lexicon = FinglishLexicon.load(path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_keeps_one_sentence_with_finglish(self):
        result = evaluate_comment("فیلم اسپویل داشت!", self.lexicon, 1)
        self.assertTrue(result.keep)

    def test_removes_multiple_sentences_before_matching(self):
        result = evaluate_comment("اسپویل داشت. خیلی بد بود.", self.lexicon, 1)
        self.assertFalse(result.keep)
        self.assertEqual(result.reason, "too_many_sentences")

    def test_removes_one_sentence_without_finglish(self):
        result = evaluate_comment("فیلم خیلی خوب بود.", self.lexicon, 1)
        self.assertFalse(result.keep)
        self.assertEqual(result.reason, "no_finglish")


if __name__ == "__main__":
    unittest.main()
