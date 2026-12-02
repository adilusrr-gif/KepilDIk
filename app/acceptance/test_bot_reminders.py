"""Personal contract reminders through the same HTTP endpoints as the assistant."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tests"))
from test_manager_api import background_server
from demo_sessions import DemoSessions


class PersonalReminders(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "demo.db"
        self.origin = self.enterContext(background_server(self.database))
        self.sessions = DemoSessions(self.origin)
        self.buyer = self.sessions.buyer_cookie
        self.seller = self.sessions.vendor_cookie

    def request(self, path, cookie, *, method="GET", body=None, expected=200):
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.origin + path, data=data, headers=headers, method=method)
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            result = json.load(response)
            self.assertEqual(response.status, expected, result)
            return result

    def test_personal_dates_survive_retry_and_restart(self):
        room = self.request("/api/rooms", self.buyer, method="POST", body={}, expected=201)
        self.sessions.accept(room)
        buyer_room = "/api" + room["customer_url"]
        seller_room = "/api" + room["contractor_url"]
        form = {"subject": "Съёмка каталога", "currency": "KZT", "items": []}
        previous = self.request(buyer_room, self.buyer, method="PUT", body={"version": 1, "form": form})
        path = buyer_room + "/reminder"
        self.assertEqual(self.request(path, self.buyer), {"due_date": None})
        for _ in range(2):
            saved = {"due_date": "2028-02-29"}
            self.assertEqual(self.request(path, self.buyer, method="PUT", body=saved), saved)
        self.assertEqual(self.request(seller_room + "/reminder", self.seller), {"due_date": None})
        self.assertEqual(self.request("/api/reminders", self.seller), {"reminders": []})
        self.request(seller_room + "/reminder", self.seller, method="PUT", body={"due_date": "2028-03-01"})

        # Restart against the same database and follow the personal link from the dashboard.
        self.origin = self.enterContext(background_server(self.database))
        own_card, = self.request("/api/contracts", self.buyer)["contracts"]
        expected = {"room_id": own_card["id"], "title": "Съёмка каталога", "url": own_card["url"],
                    "due_date": "2028-02-29"}
        self.assertEqual(self.request("/api/reminders", self.buyer), {"reminders": [expected]})
        self.assertEqual(self.request("/api" + expected["url"], self.buyer), previous)
        self.assertEqual(self.request(path, self.buyer), saved)
        for invalid in ({"due_date": "2027-02-29"}, {"due_date": "20281231"}, {"due_date": 20280101}, {}):
            self.request(path, self.buyer, method="PUT", body=invalid, expected=400)
            self.assertEqual(self.request(path, self.buyer), saved)
        self.request(path, self.buyer, method="PUT", body={"due_date": "2028-03-04"})
        self.assertEqual(self.request(path, self.buyer), {"due_date": "2028-03-04"})
        for _ in range(2):
            self.request(path, self.buyer, method="PUT", body={"due_date": None})
        self.assertEqual(self.request("/api/reminders", self.buyer), {"reminders": []})
        self.assertEqual(self.request(seller_room + "/reminder", self.seller), {"due_date": "2028-03-01"})

    def test_anonymous_and_other_accounts_have_no_access(self):
        room = self.request("/api/rooms", self.buyer, method="POST", body={}, expected=201)
        path = "/api" + room["customer_url"] + "/reminder"
        self.request("/api/reminders", None, expected=401)
        self.request(path, None, expected=401)
        self.request(path, self.seller, expected=403)
        self.request(path, self.seller, method="PUT", body={"due_date": "2027-01-01"}, expected=403)
        self.request("/api" + room["contractor_url"] + "/reminder", self.seller, expected=403)
        self.assertEqual(self.request(path, self.buyer), {"due_date": None})
