"""Exercise the contractor's own profile and the customer's published view."""
from copy import deepcopy
from pathlib import Path
import secrets
import sys
import unittest

from playwright.sync_api import expect, sync_playwright

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tests"))
from test_manager_api import background_server
from demo_sessions import DemoSessions


class ProfessionalProfile(unittest.TestCase):
    def setUp(self):
        self.origin = self.enterContext(background_server())
        self.sessions = DemoSessions(self.origin)
        engine = self.enterContext(sync_playwright())
        self.browser = engine.chromium.launch()
        self.addCleanup(self.browser.close)
        self.vendor = self.context(self.sessions.vendor_cookie)
        self.customer = self.context(self.sessions.buyer_cookie)
        self.guest = self.context()

    def context(self, cookie=None):
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 840})
        self.addCleanup(ctx.close)
        if cookie:
            name, value = cookie.split("=", 1)
            ctx.add_cookies([{"name": name, "value": value, "url": self.origin}])
        return ctx

    def test_registration_returns_to_profile_before_first_order(self):
        page = self.guest.new_page()
        page.goto(self.origin + "/profile")
        expect(page.locator("#auth-form")).to_be_visible()
        page.locator("#mode-register").click()
        page.locator("#auth-login").fill("new-demo-craftsperson")
        password = secrets.token_urlsafe(24)
        page.locator("#auth-password").fill(password)
        page.locator("#auth-confirm").fill(password)
        page.locator("#auth-terms").check()
        page.locator("#submit").click()
        expect(page.locator("#reader")).to_be_visible()
        expect(page).to_have_url(self.origin + "/profile")
        page.get_by_role("button", name="Предпросмотр").click()
        expect(page.locator("#share-info")).to_contain_text("добавьте хотя бы одну услугу")
        page.get_by_role("button", name="Заполнить профиль").click()
        expect(page.locator("#edit-name")).to_be_focused()

    def test_profile_from_workspace_to_customer_and_back(self):
        page = self.vendor.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(self.origin + "/#contract-history")
        page.get_by_role("banner").get_by_role("link", name="Профиль", exact=True).click()
        page.get_by_role("button", name="Посмотреть пример").click()
        expect(page.locator("#service-list .entry")).to_have_count(3)
        page.get_by_role("button", name="Вернуться в мой профиль").click()
        expect(page.locator("#service-list .entry")).to_have_count(0)
        page.get_by_role("button", name="Заполнить профиль").click()
        page.get_by_label("Имя или название команды").fill("Мастер Демо")
        page.get_by_label("Специализация", exact=True).fill("Инженерные работы")
        page.get_by_label("Город или регион").fill("Караганда")
        page.get_by_label("Опыт работы").fill("Оборудование учебной мастерской.")
        samples = [("Строительство", "Монтаж перегородок"), ("Слесарные работы", "Ремонт замков"),
                   ("ИТ", "Настройка сети")]
        for category, title in samples:
            page.locator("#append-service").click()
            row = page.locator("#service-fields fieldset").last
            row.get_by_label("Направление").select_option(category)
            row.get_by_label("Название услуги").fill(title)
        page.locator("#append-document").click()
        doc = page.locator("#document-fields")
        doc.get_by_label("Название документа").fill("Монтаж слаботочных систем")
        doc.get_by_label("Кем выдан").fill("Учебный центр «Пример»")
        doc.get_by_label("Год выдачи").fill("2025")
        data = (APP / "web" / "logo-mark.png").read_bytes()
        doc.locator("input[type=file]").set_input_files({"name":"пример.png","mimeType":"image/png","buffer":data})
        def lose_saved_response(route):
            self.assertEqual(route.fetch().status, 200)
            route.abort()
        page.route("**/api/profile", lose_saved_response, times=1)
        page.locator("#save-profile").click()
        expect(page.locator("#edit-status")).to_contain_text("Не удалось")
        expect(page.locator("#edit-name")).to_have_value("Мастер Демо")
        page.locator("#save-profile").click()
        expect(page.locator("#reader")).to_be_visible()
        page.reload()
        expect(page.locator("#service-list .entry")).to_have_count(3)
        expect(page.locator("#document-list .entry")).to_have_count(1)
        file_url = self.origin + page.locator("#document-list a").get_attribute("href")
        self.assertEqual(self.vendor.request.get(file_url).body(), data)
        self.assertEqual(self.customer.request.get(file_url).status, 404)
        self.assertEqual(self.guest.request.get(file_url).status, 401)
        state = self.vendor.request.get(self.origin+"/api/profile").json()
        self.assertEqual(state["version"], 1)
        self.assertIsNone(state["public_url"])
        page.set_viewport_size({"width":320,"height":760})
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
        page.get_by_role("button",name="Предпросмотр").click()
        expect(page.locator("#document-list a")).to_have_count(0)
        page.get_by_role("button",name="Опубликовать по ссылке").click()
        link = page.get_by_role("link",name="Открыть по ссылке")
        path = link.get_attribute("href")
        visitor = self.guest.new_page()
        visitor.goto(self.origin+path)
        expect(visitor.get_by_role("heading",name="Мастер Демо")).to_be_visible()
        expect(visitor.get_by_role("button", name="Выйти", exact=True)).to_have_count(0)
        expect(visitor.locator("#service-list .entry")).to_have_count(3)
        expect(visitor.locator("#document-list")).to_contain_text("Учебный центр")
        expect(visitor.locator("#document-list a")).to_have_count(0)
        self.assertNotIn("file", self.guest.request.get(self.origin+"/api"+path).json()["documents"][0])
        urls = self.customer.request.post(self.origin+"/api/rooms",data={}).json()
        self.sessions.accept(urls)
        buyer = self.customer.new_page()
        buyer.goto(self.origin+urls["customer_url"])
        expect(buyer.get_by_role("link",name="Профиль исполнителя")).to_have_attribute("href",path)
        buyer.get_by_role("banner").get_by_role("link", name="Профиль", exact=True).click()
        expect(buyer).to_have_url(self.origin + "/profile")
        expect(buyer.get_by_role("button", name="Выйти", exact=True)).to_be_visible()
        page.get_by_role("button",name="Редактировать профиль").click()
        page.get_by_label("Специализация",exact=True).fill("Монтаж и обслуживание")
        page.locator("#save-profile").click()
        expect(page.locator("#profession")).to_have_text("Монтаж и обслуживание")
        visitor.reload()
        expect(visitor.locator("#profession")).to_have_text("Инженерные работы")
        page.get_by_role("button",name="Предпросмотр").click()
        page.get_by_role("button",name="Обновить публикацию").click()
        expect(page.locator("#reader-status")).to_contain_text("опубликована")
        visitor.reload()
        expect(visitor.locator("#profession")).to_have_text("Монтаж и обслуживание")
        page.get_by_role("button",name="Снять с публикации").click()
        expect(page.locator("#reader-status")).to_contain_text("снята")
        self.assertEqual(self.guest.request.get(self.origin+path).status, 404)
        self.assertEqual(self.guest.request.get(self.origin+"/api"+path).status, 404)
        self.assertFalse(errors, errors)

    def test_invalid_input_stale_write_and_empty_accounts(self):
        path = self.origin + "/api/profile"
        self.assertEqual(self.guest.request.get(path).status,401)
        initial = self.vendor.request.get(path).json()
        self.assertEqual(initial["profile"]["services"],[])
        self.assertEqual(self.vendor.request.put(path+"/publication",data={"version":0,"publish":True}).status,400)
        p = initial["profile"]
        p["name"] = "Демо"
        p["services"] = [{"category":"ИТ","title":"Настройка сети"}]
        first = self.vendor.request.put(path,data={"version":0,"profile":p}).json()
        bad = deepcopy(p)
        bad["documents"] = [{"kind":"Диплом","title":"Пример","file":{"name":"тест.pdf","content_type":"application/pdf","data":"AA=="}}]
        self.assertEqual(self.vendor.request.put(path,data={"version":1,"profile":bad}).status,400)
        bad["documents"] = []
        bad["name"] = "Конфликт"
        self.assertEqual(self.vendor.request.put(path,data={"version":0,"profile":bad}).status,409)
        self.assertEqual(self.vendor.request.get(path).json(),first)
        self.assertEqual(self.customer.request.get(path).json()["profile"]["name"],"")
        p["services"] = []
        removed = self.vendor.request.put(path,data={"version":1,"profile":p})
        self.assertEqual(removed.status,200)
        self.assertEqual(removed.json()["profile"]["services"],[])
