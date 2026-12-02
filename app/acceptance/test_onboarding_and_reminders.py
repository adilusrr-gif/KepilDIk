"""Exercise the public onboarding and personal reminder UI with Chromium and synthetic accounts."""

from pathlib import Path
import secrets
import sys
import unittest

from playwright.sync_api import expect, sync_playwright

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tests"))
from test_manager_api import background_server
from demo_sessions import DemoSessions


class OnboardingAndReminders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = cls.enterClassContext(sync_playwright())
        cls.browser = engine.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.origin = self.enterContext(background_server())
        self.context = self.browser.new_context(viewport={"width": 320, "height": 720},
                                                timezone_id="Asia/Qyzylorda", reduced_motion="reduce")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.addCleanup(self.assertEqual, self.errors, [])

    def use_session(self, cookie):
        name, value = cookie.split("=", 1)
        self.context.add_cookies([{"name": name, "value": value, "url": self.origin}])

    def test_registration_validation_then_sign_out_and_in(self):
        page = self.page
        password = secrets.token_urlsafe(20)
        page.goto(self.origin)
        page.locator("#intro-start").click()
        form = page.locator("#auth-form")
        form.locator("[name=login]").fill("demo-ui-account")
        form.locator("[name=password]").fill(password)
        form.locator("[name=confirm]").fill(password + "x")
        form.locator("[name=accepted_terms_version]").check()
        form.locator("#submit").click()
        self.assertEqual(page.request.get(self.origin + "/api/auth/me").status, 401)
        self.assertTrue(form.locator("[name=confirm]").evaluate("input => input.validity.customError"))
        form.locator("[name=confirm]").fill(password)
        form.locator("[name=accepted_terms_version]").uncheck()
        form.locator("#submit").click()
        self.assertEqual(page.request.get(self.origin + "/api/auth/me").status, 401)
        form.locator("[name=accepted_terms_version]").check()
        form.locator("#submit").click()
        expect(page.locator("#home")).to_be_visible()
        expect(page.locator("#bot-launcher")).to_be_visible()
        self.assertEqual(page.request.get(self.origin + "/api/auth/me").json()["login"], "demo-ui-account")
        expect(page.get_by_role("button", name="Выйти", exact=True)).to_have_count(0)
        page.get_by_role("banner").get_by_role("link", name="Профиль", exact=True).click()
        expect(page).to_have_url(self.origin + "/profile")
        expect(page.locator("#account-login")).to_have_text("demo-ui-account")
        page.route("**/api/auth/logout", lambda route: route.abort(), times=1)
        page.get_by_role("button", name="Выйти", exact=True).click()
        retry = page.get_by_role("button", name="Повторить выход")
        expect(retry).to_be_enabled()
        self.assertEqual(page.request.get(self.origin + "/api/auth/me").status, 200)
        retry.click()
        expect(page.locator("#welcome")).to_be_visible()
        self.assertEqual(page.request.get(self.origin + "/api/auth/me").status, 401)
        self.assertEqual(page.request.get(self.origin + "/api/profile").status, 401)
        page.locator("#intro-skip").click()
        form.locator("[name=login]").fill("demo-ui-account")
        form.locator("[name=password]").fill(password)
        form.locator("[name=accepted_terms_version]").check()
        form.locator("#submit").click()
        expect(page.locator("#home")).to_be_visible()
        expect(page.locator("#bot-launcher")).to_have_count(1)

    def test_real_narration_plays_all_five_cards_and_recovers_from_failed_media(self):
        page = self.page
        # Keep the real decoder and ended events. Accelerate only the media clock.
        self.context.add_init_script("""{
          const AudioElement = window.Audio;
          window.playedSlides = [];
          window.Audio = class extends AudioElement {
            constructor(src) {
              super(src);
              this.defaultPlaybackRate = 8;
              this.playbackRate = 8;
              this.addEventListener('playing', () => window.playedSlides.push({
                src: new URL(this.currentSrc).pathname,
                slide: document.getElementById('intro-count').textContent
              }), {once:true});
            }
          };
        }""")
        page.goto(self.origin)
        page.route("**/audio/intro-1.mp3", lambda route: route.fulfill(status=503), times=1)
        speak = page.locator("#intro-speak")
        speak.click()
        expect(page.locator("#intro-audio-status")).to_contain_text("Не удалось")
        expect(speak).to_have_attribute("aria-pressed", "false")
        speak.click()
        pause = page.locator("#intro-pause")
        expect(page.locator("#intro-audio-status")).to_have_text("Говорит Алексей")
        self.assertEqual(pause.inner_text(), "Пауза")
        pause.click()
        expect(speak).to_have_attribute("aria-pressed", "false")
        expect(pause).to_have_text("Продолжить")
        page.evaluate("window.playedSlides = []")
        speak.click()
        expect(page.locator("#intro-count")).to_have_text("5 / 5", timeout=30000)
        expect(speak).to_have_attribute("aria-pressed", "false", timeout=12000)
        self.assertEqual(page.evaluate("window.playedSlides"),
                         [{"src": f"/audio/intro-{i}.mp3", "slide": f"{i} / 5"} for i in range(1, 6)])

    def test_personal_reminder_retries_and_notifies_each_participant(self):
        page = self.page
        sessions = DemoSessions(self.origin)
        self.use_session(sessions.buyer_cookie)
        room = page.request.post(self.origin + "/api/rooms", data={}).json()
        sessions.accept(room)
        due = "2028-03-01"
        page.clock.set_fixed_time("2028-02-29T12:00:00+05:00")
        target = self.origin + room["customer_url"]
        page.goto(target)
        page.locator("#bot-launcher").click()
        page.locator("#bot-chat-back").click()
        field = page.locator("#bot-due-date")
        field.fill(due)
        page.route("**/reminder", lambda route: route.fulfill(status=503), times=1)
        page.locator("#bot-due-save").click()
        expect(page.locator("#bot-room-status")).to_contain_text("Не удалось сохранить")
        expect(field).to_have_value(due)
        self.assertEqual(page.request.get(self.origin + "/api/reminders").json()["reminders"], [])
        page.locator("#bot-due-save").click()
        expect(page.locator("#bot-room-status")).to_have_text("Дата сохранена.")
        expect(page.locator("#bot-list strong")).to_have_text("Завтра")
        page.goto(self.origin)
        expect(page.locator("#bot-notice")).to_contain_text("Завтра")
        page.reload()
        expect(page.locator("#bot-launcher")).to_have_attribute("aria-label", "Помощник KepilDik, напоминаний 1")
        expect(page.locator("#bot-notice")).to_be_empty()
        self.use_session(sessions.vendor_cookie)
        self.assertEqual(page.request.get(self.origin + "/api/reminders").json()["reminders"], [])
        response = page.request.put(self.origin + "/api" + room["contractor_url"] + "/reminder", data={"due_date": due})
        self.assertTrue(response.ok)
        page.goto(self.origin)
        expect(page.locator("#bot-launcher")).to_have_attribute("aria-label", "Помощник KepilDik, напоминаний 1")
        expect(page.locator("#bot-notice")).to_contain_text("Завтра")
        page.clock.set_fixed_time("2028-03-01T00:01:00+05:00")
        page.locator("#bot-launcher").click()
        expect(page.locator("#bot-list strong")).to_have_text("Сегодня")
        contract, = page.request.get(self.origin + "/api/contracts").json()["contracts"]
        self.assertEqual(contract["role"], "contractor")
        page.locator("#bot-list a").click()
        expect(page).to_have_url(self.origin + contract["url"])
        page.locator("#bot-launcher").click()
        page.locator("#bot-chat-back").click()
        page.locator("#bot-due-clear").click()
        expect(page.locator("#bot-room-status")).to_have_text("Дата удалена.")
        expect(page.locator("#bot-list li")).to_have_count(0)
        self.use_session(sessions.buyer_cookie)
        self.assertEqual(page.request.get(self.origin + "/api/reminders").json()["reminders"][0]["due_date"], due)
