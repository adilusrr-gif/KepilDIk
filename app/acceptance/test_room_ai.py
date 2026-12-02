"""Drive the room assistant over HTTP with two synthetic contracts and a substitute model."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tests"))
from test_manager_api import background_server
from demo_sessions import DemoSessions
import server


class RoomAssistant(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin = self.enterContext(background_server(folder / "rooms.sqlite"))
        self.sessions = DemoSessions(self.origin)
        self.enterContext(patch.object(server, "provider_info", return_value={
            "available": True, "id": "ollama", "label": "Ollama · тест",
        }))

    def request(self, path, method="GET", body=None, expected=200):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.origin + path, data, self.sessions.headers(path), method=method)
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            result = json.load(response)
            self.assertEqual(response.status, expected, result)
            return result

    def save_offer(self, room, subject, rate):
        version = self.request(room)["version"]
        form = {"subject": subject, "currency": "KZT", "items": [
            {"name": subject, "unit": "шт.", "quantity": 2, "rate": rate, "acceptance": "Передан PDF."}
        ]}
        return self.request(room, "PUT", {"version": version, "form": form})["version"]

    def create_contract(self, subject, rate):
        links = self.request("/api/rooms", "POST", {}, 201)
        self.sessions.accept(links)
        buyer, seller = ["/api" + links[role + "_url"] for role in ("customer", "contractor")]
        self.save_offer(buyer, subject, rate)
        version = self.save_offer(seller, subject, rate)
        return buyer, seller, version

    def test_ollama_receives_only_the_selected_contract_and_current_revision(self):
        catalog, catalog_seller, version = self.create_contract("Каталог мебели", 7300)
        exhibit, _, other_version = self.create_contract("Выставочный стенд", 18500)
        self.assertEqual(version, other_version)
        info = self.request(catalog + "/manager")["provider"]
        self.assertEqual(info["id"], "ollama")
        self.assertTrue(info["available"])

        def answer(facts, history, question):
            return f'{facts["customer"]["subject"]} — {facts["customer"]["proposed_amount"]} ₸'

        model = Mock(side_effect=answer)
        self.enterContext(patch.object(server, "provider_session", return_value=("ollama", model)))
        question = {"question": "Какую сумму предлагает заказчик?", "version": version,
                    "request_id": "quote", "use_ai": True, "provider": info["id"]}
        for room, expected, excluded in (
            (catalog, "Каталог мебели — 14600 ₸", "Выставочный стенд"),
            (exhibit, "Выставочный стенд — 37000 ₸", "Каталог мебели"),
        ):
            with self.subTest(room=expected):
                first = self.request(room + "/manager", "POST", question)
                message, = first["messages"]
                self.assertEqual((message["provider"], message["mode"], message["answer"]),
                                 ("ollama", "ai", expected))
                facts, history, _ = model.call_args.args
                self.assertEqual(history, [])
                self.assertEqual(facts["version"], version)
                self.assertNotIn(excluded, json.dumps(facts, ensure_ascii=False))
                repeat = self.request(room + "/manager", "POST", question)
                self.assertEqual(repeat["messages"], [message])
        self.assertEqual(model.call_count, 2)

        revised = self.save_offer(catalog, "Каталог мебели", 9100)
        self.assertGreater(revised, version)
        next_question = dict(question, request_id="revised")
        self.request(catalog + "/manager", "POST", next_question, 409)
        next_question["version"] = revised
        updated = self.request(catalog + "/manager", "POST", next_question)
        facts, history, _ = model.call_args.args
        self.assertEqual(model.call_count, 3)
        self.assertEqual((facts["version"], facts["customer"]["proposed_amount"],
                          facts["contractor"]["proposed_amount"]), (revised, 18200, 14600))
        self.assertEqual(history, [])
        self.assertNotIn("Выставочный стенд", json.dumps(facts, ensure_ascii=False))
        self.assertEqual([m["answer"] for m in updated["messages"]],
                         ["Каталог мебели — 14600 ₸", "Каталог мебели — 18200 ₸"])
        self.assertEqual(self.request(catalog_seller + "/manager")["messages"], updated["messages"])
        self.assertEqual([m["answer"] for m in self.request(exhibit + "/manager")["messages"]],
                         ["Выставочный стенд — 37000 ₸"])
