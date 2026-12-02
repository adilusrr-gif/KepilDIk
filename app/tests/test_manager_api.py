"""Exercise the shared manager through HTTP with isolated storage and a test AI."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from http.client import RemoteDisconnected
from pathlib import Path
import sys
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import server
sys.path.insert(0, str(APP.parent / "tools"))
from demo_sessions import DemoSessions
from test_database import temporary_database


@contextmanager
def cloud_reply(**options):
    model = Mock(**options)
    with patch.object(server, "provider_session", return_value=("openai", model)):
        yield model


@contextmanager
def background_server(database=None):
    storage = temporary_database() if database is None else nullcontext(database)
    with storage as dsn, server.AgreementHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        server.initialize(dsn)
        http.database = dsn
        thread = Thread(target=http.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}"
        finally:
            http.shutdown()
            thread.join(3)


class ManagerApiTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(temporary_database())
        self.base = self.enterContext(background_server(self.db))
        self.enterContext(patch.object(server, "provider_info", return_value={"available": True, "label": "Тест"}))
        self.sessions = DemoSessions(self.base)
        urls = self.call("/api/rooms", "POST", {}, 201)
        self.sessions.accept(urls)
        self.buyer = "/api" + urls["customer_url"]
        self.seller = "/api" + urls["contractor_url"]

    def call(self, path, method="GET", body=None, status=200):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.base + path, data=data, method=method, headers=self.sessions.headers(path))
        try:
            response = urlopen(req, timeout=4)
        except HTTPError as error:
            response = error
        with response:
            result = json.load(response)
            self.assertEqual(response.status, status, result)
            return result

    def ask(self, path, question, request_id="sample", use_ai=False, version=1, status=200):
        body = dict(question=question, request_id=request_id, use_ai=use_ai, version=version)
        if use_ai is True:
            body["provider"] = "openai"
        return self.call(path + "/manager", "POST", body, status)

    def test_shared_history_role_isolation_and_replay_after_restart(self):
        before = self.call(self.buyer)
        with patch.object(server, "provider_session", side_effect=AssertionError("Unexpected AI call")):
            result = self.ask(self.buyer, "Какой следующий шаг?")
            self.assertEqual(result["role"], "customer")
            self.assertEqual(result["messages"][0]["mode"], "rules")
            self.assertTrue(result["guide"]["steps"])
            self.assertEqual(self.call(self.seller + "/manager")["messages"], result["messages"])
            new_room = self.call("/api/rooms", "POST", {}, 201)
            self.sessions.accept(new_room)
            self.assertEqual(self.call("/api" + new_room["contractor_url"] + "/manager")["messages"], [])
            self.ask(self.buyer, "Другой вопрос", status=409)
            self.ask(self.seller, "Что проверить перед приёмкой?")
            self.assertEqual(self.call(self.buyer), before)
        with background_server(self.db) as restored:
            self.base = restored
            messages = self.ask(self.buyer, "Какой следующий шаг?")["messages"]
            self.assertEqual([msg["role"] for msg in messages], ["customer", "contractor"])
            self.assertEqual(messages[0], result["messages"][0])

    def test_duplicate_ai_request_and_stale_provider_result(self):
        entered, release = Event(), Event()

        def delayed(*_):
            entered.set()
            self.assertTrue(release.wait(4))
            return "Ответ по прежней редакции"

        with cloud_reply(side_effect=delayed) as ai, ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.ask, self.buyer, "Объём работ?", "same", True, 1, 409)
            self.assertTrue(entered.wait(3))
            try:
                self.ask(self.buyer, "Объём работ?", "same", True, 1, 409)
                self.assertEqual(self.call(self.seller + "/manager")["messages"], [])
                self.call(self.seller, "PUT", {"version": 1, "form": {
                    "subject": "Новая редакция", "currency": "KZT", "items": []}})
            finally:
                release.set()
            pending.result(timeout=5)
            ai.assert_called_once()
        self.assertEqual(self.call(self.seller + "/manager")["messages"], [])
        self.ask(self.buyer, "Старая версия", version=1, status=409)
        result = self.ask(self.buyer, "Какой следующий шаг?", version=2)
        self.assertEqual(result["messages"][0]["version"], 2)

    def test_failed_provider_retries_and_local_history_is_not_forwarded(self):
        self.ask(self.seller, "Какие пункты спорные?", "local-note")
        with cloud_reply(side_effect=server.ProviderUnavailable("Сервис недоступен")):
            self.ask(self.buyer, "Проверить результат", "retry", True, status=503)
        with cloud_reply(return_value="Предлагаю обсудить объём.") as ai:
            self.ask(self.buyer, "Проверить результат", "retry", True)
            self.assertEqual(ai.call_args.args[1], [])
            self.ask(self.buyer, "Проверить результат", "retry", True)
            ai.assert_called_once()
            result = self.ask(self.seller, "Что дальше?", "follow-up", True)
            self.assertEqual([msg["mode"] for msg in result["messages"]], ["rules", "ai", "ai"])
            self.assertEqual([m["question"] for m in ai.call_args.args[1]], ["Проверить результат"])

    def test_invalid_question_and_unknown_token(self):
        self.ask(self.buyer, "   ", status=400)
        self.ask(self.buyer, "x" * 1201, status=400)
        self.ask(self.buyer, "Вопрос", use_ai="true", status=400)
        self.call("/api/room/" + "x" * 43 + "/manager", status=404)
        self.assertEqual(self.call(self.buyer + "/manager")["messages"], [])

    def test_client_disconnect_after_commit_allows_retry_without_a_duplicate(self):
        with patch.object(server.AgreementHTTPServer, "handle_error") as server_error:
            with patch.object(server.Handler, "reply", side_effect=ConnectionAbortedError()):
                with self.assertRaises(RemoteDisconnected):
                    self.ask(self.buyer, "Какой следующий шаг?", "disconnect")
            server_error.assert_not_called()
        messages = self.ask(self.buyer, "Какой следующий шаг?", "disconnect")["messages"]
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages, self.call(self.seller + "/manager")["messages"])
