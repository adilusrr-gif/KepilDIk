"""Provider changes and migration must preserve the audience of earlier conversations."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP), str(APP.parent / "tools")]
import database
import server
from test_database import temporary_database


class CloudHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(temporary_database())
        server.initialize(self.db)
        self.conn = self.enterContext(database.connect(self.db))
        with self.conn.transaction():
            links = server.create_room(self.conn)
        self.buyer = links["customer_url"].split("/")[-1]
        self.contractor = links["contractor_url"].split("/")[-1]

    def ask(self, request_id, provider=None, *, token=None, version=1):
        body = dict(request_id=request_id, question=request_id, version=version, use_ai=True)
        if provider:
            body["provider"] = provider
        return server.talk_to_manager(self.conn, token or self.buyer, "POST", body)

    def test_old_tab_and_changed_provider_do_not_send_and_can_retry(self):
        generate = Mock(return_value="Ответ")
        with patch.object(server, "provider_session", return_value=("anthropic", generate)):
            for provider in (None, "openai"):
                with self.subTest(provider=provider), self.assertRaises(server.RequestError) as failure:
                    self.ask("initial", provider)
                self.assertEqual(failure.exception.status, 409)
            generate.assert_not_called()
            messages = self.ask("initial", "anthropic")["messages"]
            self.assertEqual([(m["question"], m["provider"]) for m in messages], [("initial", "anthropic")])
            self.ask("initial", "anthropic")
            with self.assertRaises(server.RequestError) as failure:
                self.ask("initial", "gemini")
            self.assertEqual(failure.exception.status, 409)
            generate.assert_called_once()

    def test_history_excludes_legacy_local_other_cloud_other_room_and_old_revision(self):
        # Messages imported from releases without a provider have a NULL provider.
        with self.conn.transaction():
            self.conn.execute("""INSERT INTO manager_messages
                (room_id, role, request_id, version, mode, question, answer, reserved_at)
                VALUES(1, 'customer', 'legacy', 1, 'ai', 'private-local', 'local response', 0)""")
        server.initialize(self.db)
        server.initialize(self.db)
        with self.conn.transaction():
            other = server.create_room(self.conn)["customer_url"].split("/")[-1]
        generate = Mock(return_value="Синтетический ответ")
        with patch.object(server, "provider_session", return_value=("gemini", generate)):
            first = self.ask("cloud-A", "gemini")["messages"]
            self.assertEqual(first[0]["provider"], "legacy-local")
            self.assertEqual(generate.call_args.args[1], [])
        with patch.object(server, "provider_session", return_value=("openai", generate)):
            self.ask("other-room", "openai", token=other)
            self.ask("cloud-B", "openai")
            self.assertEqual(generate.call_args.args[1], [])
            self.ask("same-cloud", "openai", token=self.contractor)
            self.assertEqual([m["question"] for m in generate.call_args.args[1]], ["cloud-B"])
            with self.conn.transaction():
                self.conn.execute("UPDATE rooms SET version=2 WHERE id=1")
            self.ask("new-edition", "openai", version=2)
            self.assertEqual(generate.call_args.args[1], [])
