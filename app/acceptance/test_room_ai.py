"""Drive the room assistant through HTTP and Chromium with a substitute local model."""

import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tests"))
from test_manager_api import background_server
from demo_sessions import DemoSessions
import server
import agreement_workflow as workflow
from llm_config import ModelConfig
from manager_provider import ProviderUnavailable


def answer_from_contract(facts, history, question):
    return f'{facts["customer"]["subject"]} — {facts["customer"]["proposed_amount"]} ₸'


class RoomAssistant(unittest.TestCase):
    def setUp(self):
        self.origin = self.enterContext(background_server())
        self.sessions = DemoSessions(self.origin)
        self.enterContext(patch.object(server, "provider_info", return_value={
            "available": True, "id": "ollama", "local": True, "label": "Ollama · тест",
        }))
        self.model = Mock(side_effect=answer_from_contract)
        self.enterContext(patch.object(server, "provider_session", return_value=("ollama", self.model)))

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
                facts, history, _ = self.model.call_args.args
                self.assertEqual(history, [])
                self.assertEqual(facts["version"], version)
                self.assertNotIn(excluded, json.dumps(facts, ensure_ascii=False))
                repeat = self.request(room + "/manager", "POST", question)
                self.assertEqual(repeat["messages"], [message])
        self.assertEqual(self.model.call_count, 2)

        revised = self.save_offer(catalog, "Каталог мебели", 9100)
        self.assertGreater(revised, version)
        next_question = dict(question, request_id="revised")
        self.request(catalog + "/manager", "POST", next_question, 409)
        next_question["version"] = revised
        updated = self.request(catalog + "/manager", "POST", next_question)
        facts, history, _ = self.model.call_args.args
        self.assertEqual(self.model.call_count, 3)
        self.assertEqual((facts["version"], facts["customer"]["proposed_amount"],
                          facts["contractor"]["proposed_amount"]), (revised, 18200, 14600))
        self.assertEqual(history, [])
        self.assertNotIn("Выставочный стенд", json.dumps(facts, ensure_ascii=False))
        self.assertEqual([m["answer"] for m in updated["messages"]],
                         ["Каталог мебели — 14600 ₸", "Каталог мебели — 18200 ₸"])
        self.assertEqual(self.request(catalog_seller + "/manager")["messages"], updated["messages"])
        self.assertEqual([m["answer"] for m in self.request(exhibit + "/manager")["messages"]],
                         ["Выставочный стенд — 37000 ₸"])

    def test_ask_the_robot_in_the_browser_and_reopen_the_reply(self):
        from playwright.sync_api import expect, sync_playwright

        buyer, _, version = self.create_contract("Макет афиши", 4600)
        engine = self.enterContext(sync_playwright())
        browser = engine.chromium.launch()
        self.addCleanup(browser.close)
        context = browser.new_context(viewport={"width": 420, "height": 740})
        self.addCleanup(context.close)
        name, value = self.sessions.buyer_cookie.split("=", 1)
        context.add_cookies([{"name": name, "value": value, "url": self.origin}])
        page = context.new_page()
        page.goto(self.origin + buyer.removeprefix("/api"))
        page.locator("#bot-launcher").click()
        expect(page.locator("#bot-chat-view")).to_be_visible()
        expect(page.locator("#manager-use-ai")).to_be_checked()
        expect(page.locator("#manager-provider-label")).to_contain_text("Локальный ИИ")

        question = "Сколько предложено за макет афиши?"
        page.get_by_label("Ваш вопрос по договору").fill(question)
        page.locator("#manager-send").click()
        reply = page.locator("#manager-history li")
        expect(reply).to_have_count(1)
        expect(reply).to_contain_text(question)
        expect(reply).to_contain_text("Ответ локального ИИ")
        expect(reply.locator(".reply")).to_have_text("Макет афиши — 9200 ₸")
        self.model.assert_called_once()
        facts, history, sent = self.model.call_args.args
        self.assertEqual((facts["version"], history, sent), (version, [], question))

        page.locator("#bot-close").click()
        page.reload()
        page.locator("#bot-launcher").click()
        expect(page.locator("#bot-chat-view")).to_be_visible()
        expect(reply).to_have_count(1)
        expect(reply.locator(".reply")).to_have_text("Макет афиши — 9200 ₸")
        self.model.assert_called_once()

    def test_private_plan_checks_role_retry_and_revision(self):
        buyer, seller, version = self.create_contract("Две стойки", 12500)
        config = ModelConfig("openai", "test", "")
        self.enterContext(patch.object(workflow, "room_model_config", return_value=config))
        generate = self.enterContext(patch.object(workflow, "structured_result"))
        task = {"version": version, "request_id": "private-plan-001", "provider": "openai",
                "goal": "У меня есть фотография задания"}
        def plan(role, body, expected=200):
            return self.request(role + "/workflow/plan", "POST", body, expected)

        plan(buyer, {**task, "goal": ""}, 400)
        plan(buyer, {**task, "provider": "gemini"}, 409)
        plan(buyer, {**task, "version": version - 1}, 409)
        generate.assert_not_called()
        generate.side_effect = [ProviderUnavailable("Сервис недоступен"), {"action": "scan"},
                                {"action": "review"}, {"action": "apply"}, {"action": "sign", "run": True}]
        plan(buyer, task, 503)
        first = plan(buyer, task)
        self.assertEqual(first["action"], "scan")
        self.assertEqual(first, plan(buyer, task))
        self.assertEqual(generate.call_count, 2)
        plan(buyer, {**task, "goal": "Другая задача"}, 409)
        plan(seller, task, 503)  # A contractor cannot review their own application.
        self.assertEqual(plan(seller, task)["action"], "apply")
        plan(buyer, {**task, "request_id": "private-plan-002"}, 503)
        facts = json.loads(generate.call_args.args[1][0]["content"])
        self.assertEqual(set(facts), {"role", "goal", "qualification", "own_revision_approved"})
        for path in (buyer, seller):
            self.assertEqual(self.request(path)["version"], version)
            self.assertEqual(self.request(path + "/manager")["messages"], [])

    def test_private_recommendation_opens_real_scanner(self):
        from playwright.sync_api import expect, sync_playwright

        buyer, seller, version = self.create_contract("Монтаж мебели", 12500)
        self.enterContext(patch.object(workflow, "provider_info", return_value={
            "available": True, "id": "openai", "label": "Тестовый API"}))
        self.enterContext(patch.object(workflow, "room_model_config", return_value=ModelConfig("openai", "test", "")))
        generate = self.enterContext(patch.object(workflow, "structured_result", return_value={"action": "scan"}))
        engine = self.enterContext(sync_playwright())
        browser = engine.chromium.launch()
        self.addCleanup(browser.close)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        self.addCleanup(context.close)
        name, value = self.sessions.vendor_cookie.split("=", 1)
        context.add_cookies([{"name": name, "value": value, "url": self.origin}])
        page = context.new_page()
        page.goto(self.origin + seller.removeprefix("/api"))
        page.locator("#bot-launcher").click()
        question = page.locator("#manager-question")
        task = "Помоги перенести работы с фотографии в договор."
        question.fill(task)
        question.press("Enter")
        expect(page.locator("#assistant-goal")).to_have_value(task)
        page.locator(".kb-plan-cancel").click()
        page.locator("#assistant-plan").click()
        expect(page.locator(".kb-plan-disclosure")).to_contain_text("Тестовый API")
        expect(question).to_have_value("")
        generate.assert_not_called()
        page.get_by_role("button", name="Подобрать с ИИ").click()
        expect(page.locator(".kb-plan-run")).to_be_visible()
        expect(page.locator("#ascan-file")).not_to_be_visible()
        page.locator(".kb-plan-run").click()
        expect(page.locator("#ascan-panel")).to_have_attribute("open", "")
        scan_file = APP.parent / "preparation" / "demo-scan.png"
        page.locator("#ascan-file").set_input_files(scan_file)
        expect(page.locator("#ascan-filename")).to_contain_text("demo-scan.png")
        page.locator("#ascan-scan").click()
        source = page.locator("#ascan-source")
        expect(source).to_have_value(re.compile(r"480\s?000"), timeout=65000)
        transcription = source.input_value()
        expect(page.locator("#ascan-scan")).to_be_disabled()
        page.locator("#ascan-remove").click()
        page.locator("#ascan-file").set_input_files(scan_file)
        page.locator("#ascan-scan").click()
        expect(page.locator("#ascan-note")).to_have_text("Такой текст уже добавлен.", timeout=65000)
        expect(source).to_have_value(transcription)
        source.fill("а" * 16000)
        command = "Составь договор по описанию: установить 12 шкафов"
        question.fill(command)
        question.press("Enter")
        expect(page.locator("#ascan-note")).to_contain_text("превысили")
        expect(question).to_have_value(command)
        source.fill("Собрать 12 шкафов")
        page.locator("#ascan-subject").click()
        self.assertIn("Собрать 12 шкафов", page.locator("#subject").input_value())
        self.assertEqual(self.request(buyer)["version"], version)
        self.assertEqual(self.request(buyer)["contractor"]["subject"], "Монтаж мебели")
        self.assertEqual(self.request(buyer + "/manager")["messages"], [])
        generate.assert_called_once()
