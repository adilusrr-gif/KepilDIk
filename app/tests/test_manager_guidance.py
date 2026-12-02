import json
import unittest

from app.agreement import draft
from app.manager_guidance import ai_context, answer_local, guide


def room(*, role="customer", qualification="approved", customer_rate=8000, contractor_rate=10000):
    def offer(rate):
        return {
            "subject": "Дизайн витрины", "currency": "KZT",
            "items": [{"name": "Карточка", "quantity": 6, "unit": "шт.", "rate": rate,
                       "acceptance": "Получены PNG и исходник"}],
        }

    customer, contractor = offer(customer_rate), offer(contractor_rate)
    return {
        "role": role, "version": 5, "customer": customer, "contractor": contractor,
        "draft": draft(customer, contractor), "status": "draft",
        "approvals": {"customer": False, "contractor": False},
        "qualification": {"status": qualification, "evidence": "PRIVATE-EVIDENCE",
                          "comment": "PRIVATE-REVIEW", "attachment": {"name": "PRIVATE-FILE"}},
    }


class ManagerGuidanceTests(unittest.TestCase):
    def test_dispute_shows_two_prices_instead_of_selecting_one(self):
        state = room()
        for question in ["Какие пункты спорные?", "Предложи формулировку", "Какая сумма?"]:
            with self.subTest(question=question):
                answer = answer_local(state, question)
                for part in ["Карточка", "8 000", "10 000", "48 000", "60 000"]:
                    self.assertIn(part, answer)
        self.assertIsNone(state["draft"]["amount"])
        self.assertFalse(any(state["approvals"].values()))

    def test_relevant_actor_gets_the_qualification_step(self):
        customer = guide(room(role="customer", qualification="submitted"))["steps"][0]
        contractor = guide(room(role="contractor", qualification="submitted"))["steps"][0]
        self.assertIn("Проверьте", customer)
        self.assertIn("заказчика", contractor)
        self.assertNotEqual(customer, contractor)

    def test_acceptance_and_finished_work(self):
        state = room(customer_rate=10000)
        self.assertIn("Получены PNG и исходник", answer_local(state, "Что проверить перед приёмкой?"))
        state["approvals"] = dict(customer=True, contractor=True)
        state["status"] = "agreed"
        response = answer_local(state, "Какой следующий шаг?")
        self.assertIn("60 000", response)
        self.assertIn("PDF", response)
        self.assertNotIn("Подтвердите", response)

    def test_no_assumed_scope_and_bounded_local_mode(self):
        state = room()
        state["customer"]["items"][0]["acceptance"] = ""
        state["draft"] = draft(state["customer"], state["contractor"])
        answer = answer_local(state, "Что проверить перед приёмкой?")
        self.assertIn("Карточка", answer)
        self.assertIn("заказчик", answer)
        self.assertIn("Локальный", answer_local(state, "Какова завтра погода?"))

    def test_no_document_or_room_links_in_provider_context(self):
        state = room()
        token = "a" * 43
        state["customer"]["subject"] += " /room/" + token
        state["draft"] = draft(state["customer"], state["contractor"])
        state["debug_token"] = token
        context = ai_context(state)
        serialized = json.dumps(context, ensure_ascii=False)
        self.assertEqual(context["qualification_status"], "approved")
        for secret in ["PRIVATE-EVIDENCE", "PRIVATE-REVIEW", "PRIVATE-FILE", token]:
            self.assertNotIn(secret, serialized)
        self.assertIn("Получены PNG", serialized)
        self.assertIn("10000", serialized)

    def test_context_distinguishes_each_price_from_matched_and_confirmed_total(self):
        state = room()
        context = ai_context(state)
        self.assertEqual(context["customer"]["proposed_amount"], 48000)
        self.assertEqual(context["contractor"]["proposed_amount"], 60000)
        self.assertIsNone(context["matching_terms_amount"])
        self.assertIsNone(context["jointly_confirmed_amount"])
        state = room(customer_rate=10000)
        self.assertEqual(ai_context(state)["matching_terms_amount"], 60000)
        self.assertIsNone(ai_context(state)["jointly_confirmed_amount"])
        state["status"] = "agreed"
        state["approvals"] = dict(customer=True, contractor=True)
        self.assertEqual(ai_context(state)["jointly_confirmed_amount"], 60000)
