"""The translation worker without its model (D-216): the language of a text, the product list, long texts in pieces."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/translate"))
import cloudy_translate as worker  # noqa: E402
import groceries  # noqa: E402


class Language(unittest.TestCase):
    def test_letters_and_small_words_settle_it(self):
        self.assertEqual(worker.written_in("بدي موعد مع الدكتور بكرا"), "ar")
        self.assertEqual(worker.written_in("Appeler le plombier pour la salle de bain"), "fr")
        self.assertEqual(worker.written_in("Pick up the kids from school"), "en")
        self.assertIsNone(worker.written_in("Pizza"))
        self.assertIsNone(worker.written_in("خرید نان از کجا"))  # Persian is not Arabic

    def test_the_original_is_recognised_among_the_answers(self):
        answers = {"en": "Buy bread", "fr": "Acheter du pain", "ar": "شراء الخبز"}
        self.assertEqual(worker.recognised("acheter pain", answers, None), "fr")
        self.assertEqual(worker.recognised("Brot kaufen", answers, "fr"), "other")


class Products(unittest.TestCase):
    def test_every_line_has_three_languages(self):
        for product in groceries.PRODUCTS:
            self.assertEqual(sorted(product), ["ar", "en", "fr"])
            self.assertTrue(all(all(forms) for forms in product.values()), product)

    def test_the_writer_decides_between_two_products(self):
        self.assertEqual(groceries.product("Raisins", "fr"), ("fr", {"en": "Grapes", "ar": "عنب"}))
        self.assertEqual(groceries.product("raisins", "en"), ("en", {"fr": "Raisins secs", "ar": "زبيب"}))
        self.assertIsNone(groceries.product("Raisins", None))

    def test_spelling_and_number(self):
        self.assertEqual(groceries.product("peche", "fr")[1]["en"], "Peach")
        self.assertEqual(groceries.product("Oeufs", "fr")[1]["en"], "Eggs")
        self.assertEqual(groceries.product("بندورة", None)[1]["fr"], "Tomates")
        self.assertIsNone(groceries.product("Riz basmati", "fr"))

    def test_only_shopping_items_use_the_list(self):
        class Asked(Exception):
            pass

        class Engine(worker.Engine):
            def ask(self, body):
                raise Asked

        self.assertEqual(Engine().translate("shopping item", "Dates", "en")["texts"]["fr"], "Dattes")
        with self.assertRaises(Asked):
            Engine().translate("task", "Dates", "en")


class Pieces(unittest.TestCase):
    def test_they_join_to_the_text(self):
        text = "Une phrase assez longue pour compter. " * 60 + "\n\n" + "mot " * 500
        pieces = worker.parts(text)
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(len(p) <= worker.CHUNK for p in pieces))


if __name__ == "__main__":
    unittest.main()
