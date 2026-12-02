import unittest

from app.agreement import draft


def item(name="Экран", quantity=3, rate=15000, acceptance="Получен макет в Figma"):
    return dict(name=name, quantity=quantity, unit="шт.", rate=rate, acceptance=acceptance)


def proposal(*items, **updates):
    return {"subject": "Дизайн сайта", "items": list(items), "currency": "KZT", **updates}


class AgreementTests(unittest.TestCase):
    def test_demo_dispute_then_agree_to_60000_tenge(self):
        subject = "Подготовка карточек товаров для каталога"
        acceptance = "На каждую карточку переданы PNG 1200×1200 и исходник Figma"
        args = dict(name="Карточка товара", quantity=6, acceptance=acceptance)
        customer = proposal(item(**args, rate=8000), subject=subject)
        contractor = proposal(item(**args, rate=10000), subject=subject)
        disputed = draft(customer, contractor)
        self.assertIsNone(disputed["amount"])
        self.assertEqual(disputed["criteria"], [f"Карточка товара: {acceptance}"])
        self.assertEqual(len(disputed["issues"]), 1)
        self.assertEqual(draft(contractor, contractor)["amount"], 60000)

    def test_reverse_order_and_whole_tenge(self):
        screen = item()
        manual = item("Инструкция", 1, 3000, "Получен PDF")
        offer = draft(proposal(screen, manual), proposal(manual, screen))
        self.assertEqual(offer["status"], "ready")
        self.assertEqual(offer["amount"], 48000)
        self.assertEqual(offer["issues"], [])
        self.assertEqual({row["total"] for row in offer["scope"]}, {3000, 45000})
        self.assertTrue(all(row["status"] == "matched" for row in offer["scope"]))

    def test_mismatched_rate_shows_both_rates_without_a_total(self):
        offer = draft(proposal(item(rate=14000)), proposal(item(rate=15000)))
        row = offer["scope"][0]
        self.assertEqual(row["customer"]["rate"], 14000)
        self.assertEqual(row["contractor"]["rate"], 15000)
        self.assertIsNone(row["total"])
        self.assertIsNone(offer["amount"])
        self.assertEqual(row["status"], "disputed")

    def test_similar_names_and_different_acceptance_remain_unresolved(self):
        for left, right in [(item("Экран"), item("Страница")),
                            (item(), item(acceptance="Получен PDF"))]:
            with self.subTest(left=left, right=right):
                offer = draft(proposal(left), proposal(right))
                self.assertTrue(offer["issues"])
                self.assertIsNone(offer["amount"])

    def test_repeated_item_name_blocks_ambiguous_match(self):
        offer = draft(proposal(item(), item()), proposal(item()))
        self.assertIsNone(offer["amount"])
        self.assertEqual(offer["scope"][0]["status"], "disputed")

    def test_invalid_or_incomplete_values_block_totals(self):
        empty = proposal(item())
        for incomplete in [None, {}, proposal(), proposal(item(name="")), proposal(item(rate=-1)),
                           proposal(item(quantity=True)), proposal(item(quantity=0)),
                           proposal(item(acceptance="")), proposal(item(), currency="USD"),
                           proposal(item(), subject="Дизайн приложения")]:
            with self.subTest(incomplete=incomplete):
                offer = draft(empty, incomplete)
                self.assertTrue(offer["issues"])
                self.assertIsNone(offer["amount"])
                self.assertEqual(offer["status"], "needs_review")
