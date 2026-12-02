"""Exercise private tools in two authenticated browser sessions."""

from pathlib import Path
import sys
import unittest

from playwright.sync_api import expect, sync_playwright

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tests"))
from test_manager_api import background_server
from demo_sessions import DemoSessions


class AssistantActions(unittest.TestCase):
    def setUp(self):
        self.origin = self.enterContext(background_server())
        sessions = DemoSessions(self.origin)
        engine = self.enterContext(sync_playwright())
        browser = engine.chromium.launch()
        self.addCleanup(browser.close)
        contexts = []
        for cookie in (sessions.buyer_cookie, sessions.vendor_cookie):
            context = browser.new_context()
            self.addCleanup(context.close)
            name, value = cookie.split("=", 1)
            context.add_cookies([{"name": name, "value": value, "url": self.origin}])
            contexts.append(context)
        self.buyer, self.vendor = contexts
        response = self.buyer.request.post(self.origin + "/api/rooms", data={})
        self.assertEqual(response.status, 201)
        urls = response.json()
        sessions.accept(urls)
        self.buyer_url = self.origin + urls["customer_url"]
        self.vendor_url = self.origin + urls["contractor_url"]
        self.buyer_api = self.origin + "/api" + urls["customer_url"]
        self.vendor_api = self.origin + "/api" + urls["contractor_url"]

    def open_chat(self, context, url):
        page = context.new_page()
        page.goto(url)
        page.locator("#bot-launcher").click()
        expect(page.locator("#assistant-stage")).to_be_enabled()
        return page

    def test_draft_preview_transfer_and_explicit_save(self):
        page = self.open_chat(self.buyer, self.buyer_url)
        page.locator("#manager-question").fill("Подготовь смету")
        page.locator("#manager-send").click()
        draft = page.locator(".as-offer")
        for key, value in {"subject": "Макет каталога", "name": "Страница", "quantity": "2",
                           "unit": "стр.", "rate": "12500", "acceptance": "Передан PDF"}.items():
            draft.locator(f"[name={key}]").fill(value)
        quantity = draft.locator("[name=quantity]")
        quantity.fill("0")
        draft.get_by_text("Предпросмотр сметы").click()
        expect(quantity).to_be_focused()
        expect(draft.locator(".as-preview")).to_be_hidden()
        quantity.fill("2")
        draft.get_by_text("Предпросмотр сметы").click()
        expect(draft.locator(".as-preview")).to_contain_text("25 000 ₸")
        initial = self.buyer.request.get(self.buyer_api).json()
        self.assertEqual(initial["customer"]["items"], [])
        self.assertEqual(self.buyer.request.get(self.buyer_api + "/manager").json()["messages"], [])
        draft.get_by_role("button", name="Перенести в мою форму").click()
        expect(page.locator("#save")).to_be_focused()
        expect(page.locator("#subject")).to_have_value("Макет каталога")
        self.assertEqual(self.buyer.request.get(self.buyer_api).json()["version"], initial["version"])
        page.locator("#save").click()
        expect(page.locator("#form-note")).to_contain_text("сохранено")
        saved = self.vendor.request.get(self.vendor_api).json()
        self.assertEqual(saved["customer"]["items"][0]["rate"], 12500)
        self.assertEqual(saved["customer"]["items"][0]["quantity"], 2)
        self.assertEqual(saved["contractor"]["items"], [])
        vendor = self.open_chat(self.vendor, self.vendor_url)
        vendor.locator("#assistant-stage").select_option("compare")
        vendor.get_by_role("button", name="Взять условия второй стороны в черновик").click()
        peer_draft = vendor.locator(".as-offer")
        expect(peer_draft.locator("[name=acceptance]")).to_have_value("Передан PDF")
        peer_draft.get_by_text("Предпросмотр сметы").click()
        peer_draft.get_by_role("button", name="Перенести в мою форму").click()
        vendor.locator("#save").click()
        expect(vendor.locator("#form-note")).to_contain_text("сохранено")
        agreed = self.buyer.request.get(self.buyer_api).json()
        self.assertEqual(agreed["customer"], agreed["contractor"])
        self.assertEqual(agreed["draft"]["amount"], 25000)

    def test_conflict_keeps_working_form_and_private_inputs(self):
        page = self.open_chat(self.buyer, self.buyer_url)
        page.locator("#assistant-stage").select_option("offer")
        draft = page.locator(".as-offer")
        draft.locator("[name=subject]").fill("Личный черновик заказчика")
        page.locator("#bot-close").click()
        page.locator("#subject").fill("Отдельная правка в комнате")
        version = self.vendor.request.get(self.vendor_api).json()["version"]
        response = self.vendor.request.put(self.vendor_api, data={
            "version": version, "form": {"subject": "Новая редакция исполнителя", "currency": "KZT", "items": []}
        })
        self.assertEqual(response.status, 200)
        expect(page.locator("#conflict")).to_be_visible(timeout=8000)
        page.locator("#bot-launcher").click()
        expect(draft.locator(".as-notice")).to_contain_text("изменилась редакция")
        expect(draft.locator("[name=subject]")).to_have_value("Личный черновик заказчика")
        expect(page.locator("#subject")).to_have_value("Отдельная правка в комнате")
        self.assertEqual(self.vendor.request.get(self.vendor_api).json()["customer"]["subject"], "")

    def test_private_scan_commands_survive_room_load_failure(self):
        page = self.buyer.new_page()
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        page.route(self.buyer_api, lambda route: route.fulfill(status=503, json={"error": "Тестовое отключение"}))
        page.goto(self.buyer_url)
        page.locator("#bot-launcher").click()
        field = page.locator("#manager-question")
        for command in ("Сканируй документ", "Составь договор по описанию: личные сведения для черновика"):
            field.fill(command)
            page.locator("#manager-send").click()
            expect(page.locator("#assistant-action-note")).to_contain_text("ещё не загружены")
            expect(field).to_have_value(command)
        self.assertEqual(posts, [])
        self.assertEqual(self.buyer.request.get(self.buyer_api + "/manager").json()["messages"], [])

    def test_private_role_commands_and_qualification_handoff(self):
        buyer = self.open_chat(self.buyer, self.buyer_url)
        vendor = self.open_chat(self.vendor, self.vendor_url)
        for page, allowed, restricted in ((buyer, "review", "apply"), (vendor, "apply", "review")):
            expect(page.locator(f"#assistant-stage option[value={allowed}]")).to_have_count(1)
            expect(page.locator(f"#assistant-stage option[value={restricted}]")).to_have_count(0)
        buyer.locator("#manager-question").fill("Подай заявку на допуск")
        buyer.locator("#manager-send").click()
        expect(buyer.locator(".as-step")).to_contain_text("Заявку подаёт исполнитель")
        vendor.locator("#assistant-stage").select_option("apply")
        vendor.get_by_role("button", name="Открыть мою заявку").click()
        expect(vendor.locator("#q-specialty")).to_be_focused()
        vendor.locator("#q-specialty").fill("Дизайнер")
        vendor.locator("#q-title").fill("Каталог")
        vendor.locator("#q-evidence").fill("Подготовлены макеты двух страниц.")
        vendor.locator("#q-submit").click()
        expect(vendor.locator("#q-note")).to_contain_text("переданы")
        buyer.locator("#assistant-stage").select_option("review")
        buyer.get_by_role("button", name="Рассмотреть заявку").click()
        expect(buyer.locator("#q-comment")).to_be_focused()
        self.assertEqual(self.buyer.request.get(self.buyer_api).json()["qualification"]["status"], "submitted")
        buyer.locator("#q-approve").click()
        expect(buyer.locator("#q-note")).to_contain_text("сохранено")
        self.assertEqual(self.buyer.request.get(self.buyer_api + "/manager").json()["messages"], [])

        form = {"subject": "Верстка каталога", "currency": "KZT", "items": [
            {"name": "Страница", "quantity": 2, "unit": "стр.", "rate": 1000, "acceptance": "Передан PDF"}
        ]}
        version = self.buyer.request.get(self.buyer_api).json()["version"]
        for context, url in ((self.buyer, self.buyer_api), (self.vendor, self.vendor_api)):
            response = context.request.put(url, data={"version": version, "form": form})
            self.assertEqual(response.status, 200)
            version = response.json()["version"]
        for page in (buyer, vendor):
            page.locator("#bot-launcher").click()
            page.locator("#assistant-stage").select_option("approve")
            page.get_by_role("button", name="Перейти к подтверждению").click()
            expect(page.locator("#approve")).to_be_focused()
            page.locator("#approve").click()
            expect(page.locator("#approve-note")).to_contain_text("записано")
        buyer.locator("#bot-launcher").click()
        buyer.locator("#assistant-stage").select_option("pdf")
        buyer.get_by_role("button", name="Перейти к выпуску PDF").click()
        expect(buyer.locator("#document-issue")).to_be_focused()
        buyer.locator("#document-issue").click()
        expect(buyer.locator("#document-qr")).to_be_visible()
        buyer.locator("#bot-launcher").click()
        buyer.locator("#assistant-stage").select_option("sign")
        buyer.get_by_role("button", name="Перейти к подписанию").click()
        expect(buyer.locator("#document-sign")).to_be_focused()
        submit_style = buyer.locator("#document-sign").evaluate("el => getComputedStyle(el).backgroundImage")
        self.assertIn("rgb(0, 100, 70)", submit_style)
        qr = self.buyer.new_page()
        qr.goto(self.origin + buyer.locator("#document-qr").get_attribute("href"))
        expect(qr.locator("body")).to_have_css("background-color", "rgb(238, 227, 209)")
        expect(qr.locator("main")).to_have_css("background-color", "rgb(255, 252, 245)")
        result = self.buyer.request.get(self.buyer_api + "/document").json()
        self.assertEqual(result["documents"][0]["signatures"], {})

    def test_lost_approval_response_is_checked_without_repeating_the_post(self):
        state = self.buyer.request.get(self.buyer_api).json()
        qualification = {"specialty": "Верстка", "evidence_title": "Каталог", "evidence": "Готовый макет."}
        state = self.vendor.request.put(self.vendor_api + "/qualification",
                                        data={**qualification, "version": state["version"]}).json()
        state = self.buyer.request.post(self.buyer_api + "/qualification/review",
                                        data={"decision": "approved", "version": state["version"]}).json()
        form = {"subject": "Макет", "currency": "KZT", "items": [
            {"name": "Страница", "quantity": 2, "unit": "стр.", "rate": 1000, "acceptance": "Передан PDF"}
        ]}
        for context, url in ((self.buyer, self.buyer_api), (self.vendor, self.vendor_api)):
            state = context.request.put(url, data={"version": state["version"], "form": form}).json()
        version = state["version"]
        page = self.buyer.new_page()
        page.goto(self.buyer_url)
        sent = []

        def disconnect(route):
            sent.append(route.request.post_data_json)
            if len(sent) == 2:
                # The server commits the second click, but Chromium never receives the response.
                self.assertEqual(route.fetch().status, 200)
            route.abort("connectionreset")

        page.route(self.buyer_api + "/approve", disconnect)
        approve = page.locator("#approve")
        approve.click()
        expect(page.locator("#approve-note.error")).to_be_visible()
        self.assertFalse(self.vendor.request.get(self.vendor_api).json()["approvals"]["customer"])
        expect(approve).to_be_enabled()
        approve.click()
        expect(page.locator("#approve-note")).to_contain_text("записано")
        expect(approve).to_be_disabled()
        observed = self.vendor.request.get(self.vendor_api).json()
        self.assertEqual(observed["approvals"], {"customer": True, "contractor": False})
        self.assertEqual(observed["version"], version)
        self.assertEqual(sent, [{"version": version}] * 2)
