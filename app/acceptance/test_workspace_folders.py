"""Open both folders through the served interface, using a real Chromium browser."""

from pathlib import Path
import sys
import unittest

from playwright.sync_api import expect, sync_playwright

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tests"))
from test_manager_api import background_server
from demo_sessions import DemoSessions


class WorkspaceFolders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = cls.enterClassContext(sync_playwright())
        cls.browser = engine.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.origin = self.enterContext(background_server())
        sessions = DemoSessions(self.origin)
        context = self.browser.new_context(viewport={"width": 1366, "height": 900})
        self.addCleanup(context.close)
        name, value = sessions.buyer_cookie.split("=", 1)
        context.add_cookies([{"name": name, "value": value, "url": self.origin}])
        self.page = context.new_page()
        self.page.goto(self.origin)

    def contracts(self):
        response = self.page.request.get(self.origin + "/api/contracts")
        self.assertTrue(response.ok)
        return response.json()["contracts"]

    def test_creation_retries_after_saved_response_is_lost(self):
        page = self.page
        original = {}

        def lose_response(route):
            response = route.fetch()
            self.assertEqual(response.status, 201)
            original.update(response.json())
            route.abort()

        page.locator("#room-toggle").click()
        page.route("**/api/rooms", lose_response, times=1)
        page.locator("#create").click()
        expect(page.locator("#home-notice")).to_contain_text("повторите")
        self.assertEqual(len(self.contracts()), 1)
        page.reload()
        if page.locator("#room-toggle").get_attribute("aria-expanded") != "true":
            page.locator("#room-toggle").click()
        page.locator("#create").click()
        expect(page.locator("#invites")).to_be_visible()
        self.assertEqual(len(self.contracts()), 1)
        invitations = page.locator("#invite-grid input")
        self.assertEqual([item.input_value() for item in invitations.all()],
                         [self.origin + original[role + "_url"] for role in ("customer", "contractor")])
        page.reload()
        if page.locator("#room-toggle").get_attribute("aria-expanded") != "true":
            page.locator("#room-toggle").click()
        page.locator("#create").click()
        expect(page.locator("#invites")).to_be_visible()
        self.assertEqual(len(self.contracts()), 2)

    def assert_fits_viewport(self):
        width, available = self.page.evaluate(
            "() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]"
        )
        self.assertLessEqual(width, available)

    def test_workspace_uses_the_sign_in_palette(self):
        public = self.browser.new_page()
        self.addCleanup(public.close)
        public.goto(self.origin + "/#login")
        expect(public.locator("#auth-form")).to_be_visible()
        card = public.locator(".auth-card")
        warm_white = "rgb(251, 248, 242)"
        expect(card).to_have_css("background-color", warm_white)
        card_fill = card.evaluate("el => getComputedStyle(el).backgroundImage")
        self.assertIn("rgb(254, 252, 246)", card_fill)
        self.assertIn("rgb(248, 245, 236)", card_fill)
        cream = public.locator("#auth-login").evaluate("el => getComputedStyle(el).backgroundColor")
        ink = public.locator("#auth-title").evaluate("el => getComputedStyle(el).color")
        action = public.locator("#submit").evaluate("el => getComputedStyle(el).backgroundImage")
        self.assertNotEqual(action, "none")

        page = self.page
        page.set_viewport_size({"width": 320, "height": 740})
        expect(page.locator("body")).to_have_css("background-color", warm_white)
        expect(page.locator("body")).to_have_css("background-image", card_fill)
        expect(page.locator(".desk-heading h1")).to_have_css("color", ink)
        page.locator("#room-toggle").click()
        expect(page.locator("#create")).to_have_css("background-image", action)
        page.goto(self.origin + "/profile")
        expect(page.locator("#reader")).to_be_visible()
        expect(page.locator("html")).to_have_css("background-color", warm_white)
        expect(page.locator("html")).to_have_css("background-image", card_fill)
        expect(page.locator(".sheet:visible").first).to_have_css("background-color", cream)
        page.locator("#bot-launcher").click()
        expect(page.locator("#bot-panel")).to_have_css("background-color", cream)
        self.assert_fits_viewport()

    def click_cover(self, selector):
        cover = self.page.locator(selector)
        cover.scroll_into_view_if_needed()
        box = cover.bounding_box()
        self.assertIsNotNone(box)
        self.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

    def test_create_return_search_retry_and_reopen_the_same_contract(self):
        page = self.page
        room_toggle = page.locator("#room-toggle")
        archive_toggle = page.locator("#history-toggle")
        archive_link = page.locator("#history-list a")
        expect(room_toggle).to_have_attribute("aria-expanded", "false")
        expect(archive_toggle).to_have_attribute("aria-expanded", "false")
        archive_toggle.press("Enter")
        expect(page.locator("#history-content")).to_be_visible()
        room_toggle.press("Space")
        expect(page.locator("#history-content")).to_be_hidden()
        expect(page.locator("#room-content")).to_be_visible()
        page.keyboard.press("Escape")
        expect(room_toggle).to_be_focused()
        expect(page.locator("#room-content")).to_be_hidden()
        self.assertEqual(self.contracts(), [])

        room_toggle.click()
        page.locator("#create").click()
        expect(page.locator("#invites")).to_be_visible()
        invitations = page.locator("#invite-grid input[readonly]")
        expect(invitations).to_have_count(2)
        buyer_invite, vendor_invite = (item.input_value() for item in invitations.all())
        self.assertNotEqual(vendor_invite, buyer_invite)
        self.assertTrue(buyer_invite.startswith(self.origin + "/room/"))
        self.assertTrue(vendor_invite.startswith(self.origin + "/room/"))
        page.locator("#invite-grid a").click()
        expect(page).to_have_url(buyer_invite)
        expect(page.locator("#workspace")).to_be_visible()
        expect(page.locator("#room-subtitle")).to_contain_text("заказчик")
        subject = "Каталог керамики для демомагазина"
        page.locator("#subject").fill(subject)
        page.locator("#save").click()
        expect(page.locator("#form-note")).to_contain_text("Предложение сохранено")
        contract, = self.contracts()
        self.assertEqual(contract["subject"], subject)

        page.route("**/api/contracts", lambda route: route.fulfill(status=503), times=1)
        page.locator("#room-back").click()
        expect(archive_toggle).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#history-message")).to_contain_text("Обновить")
        page.locator("#history-refresh").click()
        expect(archive_link).to_have_count(1)
        expect(archive_link).to_have_attribute("href", contract["url"])
        expect(page.locator("#history-list")).to_contain_text(subject)
        page.locator("#history-search").fill("Несуществующий заказ")
        expect(archive_link).to_have_count(0)
        expect(page.locator("#history-message")).to_contain_text("не найдены")
        page.locator("#history-search").fill("")
        archive_link.click()
        expect(page).to_have_url(self.origin + contract["url"])
        expect(page.locator("#workspace")).to_be_visible()
        expect(page.locator("#subject")).to_have_value(subject)
        page.go_back()
        expect(archive_toggle).to_have_attribute("aria-expanded", "true")
        expect(archive_link).to_have_attribute("href", contract["url"])
        page.locator("#history-search").press("Escape")
        expect(archive_toggle).to_be_focused()
        expect(page.locator("#history-content")).to_be_hidden()
        self.assertEqual(self.contracts(), [contract])

    def test_folders_and_room_fit_320_pixels(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 740})
        expect(page.locator("#home")).to_be_visible()
        self.assert_fits_viewport()
        self.click_cover("#room-stage .folder-scene")
        page.locator("#create").click()
        expect(page.locator("#invites")).to_be_visible()
        self.assert_fits_viewport()
        self.click_cover("#folder-stage .folder-scene")
        open_contract = page.locator("#history-list a")
        expect(open_contract).to_be_visible()
        self.assert_fits_viewport()
        open_contract.click()
        expect(page.locator("#workspace")).to_be_visible()
        self.assert_fits_viewport()
        page.locator("#room-back").click()
        expect(open_contract).to_be_visible()
        self.assertEqual(len(self.contracts()), 1)
