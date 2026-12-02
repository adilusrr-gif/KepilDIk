import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP.parent / "tools"))
from demo_sessions import DemoSessions
from test_manager_api import background_server
import agreement_workflow as workflow

SOURCE = "Монтаж мебели. Объём 12 шкафов. Сумма 480000 тенге."


def fixture():
    return {"subject": "Монтаж шкафов", "subject_quote": "Монтаж мебели.",
            "items": [{"name":"Монтаж шкафа", "quantity":12, "unit":"шкаф", "rate":None,
                       "total":480000, "acceptance":"", "quote":SOURCE}],
            "questions":["Как заказчик проверит качество монтажа?"]}


class ContractPreparation(unittest.TestCase):
    def test_order_total_does_not_price_two_rows_from_overlapping_quotes(self):
        source = "Монтаж 12 шкафов. Сборка 4 столов. Общая стоимость заказа: 480000 тенге."
        current = fixture()
        current.update(subject="Монтаж мебели", subject_quote="Монтаж 12 шкафов.")
        first = dict(current["items"][0], name="Монтаж шкафов", quote=source)
        second = dict(first, name="Сборка столов", quantity=4, quote=source.split(". ", 1)[1])
        current["items"] = [first, second]
        result = workflow.validate_preview(current, source)
        self.assertEqual([item["rate"] for item in result["form"]["items"]], [None, None])
        self.assertTrue(any("распредел" in question for question in result["questions"]))
        # A global total remains global when the model quotes it in only one row.
        second.update(quote="Сборка 4 столов.", total=None)
        result = workflow.validate_preview(current, source)
        self.assertEqual([item["rate"] for item in result["form"]["items"]], [None, None])

    def test_model_cannot_charge_the_order_total_for_each_unit(self):
        current = fixture()
        current["items"][0].update(rate=480000, total=None)
        self.assertEqual(workflow.validate_preview(current, SOURCE)["form"]["items"][0]["rate"], 40000)
        current["items"].append(dict(current["items"][0], name="Сборка"))
        result = workflow.validate_preview(current, SOURCE)
        self.assertTrue(all(item["rate"] is None for item in result["form"]["items"]))
        for row in current["items"]:
            row.update(rate=None, total=480000)
        result = workflow.validate_preview(current, SOURCE)
        self.assertTrue(all(item["rate"] is None for item in result["form"]["items"]))

    def test_rejects_missing_and_extra_schema_fields(self):
        current = fixture()
        del current["items"][0]["rate"]
        with self.assertRaises(ValueError):
            workflow.validate_preview(current, SOURCE)
        with self.assertRaises(ValueError):
            workflow.validate_preview({**fixture(), "published": True}, SOURCE)

    def test_rejects_untraceable_amount_or_citation(self):
        current = fixture()
        current["items"][0]["rate"] = 8888
        with self.assertRaises(ValueError):
            workflow.validate_preview(current, SOURCE)
        current = fixture()
        current["items"][0]["quote"] = "Unrelated text"
        with self.assertRaises(ValueError):
            workflow.validate_preview(current, SOURCE)

    def test_foreign_currency_and_unsupported_criteria_remain_open(self):
        doc = SOURCE.replace("тенге", "евро")
        current = fixture()
        current["items"][0].update(quote=doc, acceptance="Гарантия 5 лет")
        result = workflow.validate_preview(current, doc)
        self.assertIsNone(result["form"]["items"][0]["rate"])
        self.assertEqual(result["form"]["items"][0]["acceptance"], "")
        self.assertIn("валюту", " ".join(result["questions"]))

    def test_preview_and_replay_through_authenticated_room(self):
        base = self.enterContext(background_server())
        accounts = DemoSessions(base)

        def request(path, payload=None, status=200):
            data = None if payload is None else json.dumps(payload).encode()
            try:
                res = urlopen(Request(base + path, data, accounts.headers(path)), timeout=8)
            except HTTPError as exc:
                res = exc
            with res:
                result = json.load(res)
                self.assertEqual(res.status, status, result)
                return result

        urls = request("/api/rooms", {}, 201)
        accounts.accept(urls)
        buyer = "/api" + urls["customer_url"]
        state = request(buyer)
        unavailable = {"available": False, "id": None, "label": "", "reason": "Нет облачного ключа."}
        with patch.object(workflow, "cloud_provider_info", return_value=unavailable):
            self.assertEqual(request(buyer + "/workflow/provider"), unavailable)
        payload = dict(version=state["version"], source=SOURCE, provider="openai", request_id="test-preview-0123")
        config = SimpleNamespace(provider="openai", model="test")
        endpoint = buyer + "/workflow/generate"
        with patch.object(workflow, "resolve_config", return_value=config), patch.object(
            workflow, "structured_result", side_effect=workflow.ProviderUnavailable("Тестовый API недоступен")
        ):
            request(endpoint, payload, 503)
        self.assertEqual(request(buyer), state)
        with patch.object(workflow, "resolve_config", return_value=config), patch.object(workflow, "structured_result", return_value=fixture()) as call:
            request(endpoint, {**payload, "provider":"gemini"}, 409)
            result = request(endpoint, payload)
            self.assertEqual(result["form"]["items"][0]["rate"], 40000)
            self.assertEqual(result["subject_quote"], "Монтаж мебели.")
            self.assertEqual(result, request(endpoint, payload))
            request(endpoint, {**payload, "source":"Другое задание"}, 409)
            call.assert_called_once()
        self.assertEqual(request(buyer), state)
