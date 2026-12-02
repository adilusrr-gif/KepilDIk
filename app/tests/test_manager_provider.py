"""Provider contract tests. All calls terminate at a fake HTTPS connection."""

import http.client
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import manager_provider as provider
from llm_config import ConfigError


KEY = "test-credential-for-transport-only"
QUESTION = "Какую редакцию мы обсуждаем?"
MODEL = "sample-model"
ROUTES = {
    "openai": ("api.openai.com", "/v1/chat/completions", "authorization", "Bearer " + KEY),
    "anthropic": ("api.anthropic.com", "/v1/messages", "x-api-key", KEY),
    "gemini": ("generativelanguage.googleapis.com", f"/v1beta/models/{MODEL}:generateContent", "x-goog-api-key", KEY),
}


def generate_response(name, text, truncated=False):
    if name == "openai":
        return {"choices": [{"message": {"role": "assistant", "content": text},
                             "finish_reason": "length" if truncated else "stop"}]}
    if name == "anthropic":
        return {"role": "assistant", "content": [{"type": "text", "text": text}],
                "stop_reason": "max_tokens" if truncated else "end_turn"}
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]},
                            "finishReason": "MAX_TOKENS" if truncated else "STOP"}]}


class CloudModelAdapter(unittest.TestCase):
    def setUp(self):
        self.config = self.enterContext(patch.object(provider, "resolve_config"))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("Unexpected network access")))
        self.https = self.enterContext(patch.object(http.client, "HTTPSConnection"))
        self.connection = self.https.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200

    def use_provider(self, name):
        self.config.return_value = SimpleNamespace(provider=name, model=MODEL, api_key=KEY)

    def respond(self, data):
        self.response.read.return_value = json.dumps(data, ensure_ascii=False).encode("utf-8")

    def ask(self):
        return provider.answer_ai({"role": "customer", "version": 4}, [], QUESTION)

    def test_authenticated_requests_and_structured_answers_on_all_three_routes(self):
        for name, (host, path, credential_header, credential_value) in ROUTES.items():
            with self.subTest(provider=name):
                self.https.reset_mock()
                self.use_provider(name)
                self.respond(generate_response(name, json.dumps({"answer": "Обсуждается редакция 4."})))
                self.assertEqual(self.ask(), "Обсуждается редакция 4.")
                self.https.assert_called_once()
                self.assertEqual(self.https.call_args.args[0], host)
                self.connection.request.assert_called_once()
                request = self.connection.request.call_args
                self.assertEqual(request.args[:2], ("POST", path))
                data = json.loads(request.kwargs["body"])
                headers = {key.lower(): val for key, val in request.kwargs["headers"].items()}
                self.assertEqual(headers[credential_header], credential_value)
                self.assertEqual([k for k, value in headers.items() if KEY in value], [credential_header])
                payload_text = json.dumps(data, ensure_ascii=False)
                self.assertIn(QUESTION, payload_text)
                self.assertNotIn(KEY, payload_text)
                if name == "openai":
                    self.assertEqual(data["model"], MODEL)
                    self.assertTrue(data["response_format"]["json_schema"]["strict"])
                    schema = data["response_format"]["json_schema"]["schema"]
                elif name == "anthropic":
                    self.assertIn("anthropic-version", headers)
                    self.assertEqual(data["model"], MODEL)
                    schema = data["output_config"]["format"]["schema"]
                else:
                    generation = data["generationConfig"]
                    self.assertEqual(generation["responseMimeType"], "application/json")
                    schema = generation.get("responseJsonSchema") or generation["responseSchema"]
                self.assertEqual(schema["required"], ["answer"])

    def test_provider_status_and_missing_key_do_not_contact_cloud(self):
        self.use_provider("openai")
        status = provider.provider_info()
        self.assertTrue(status["available"])
        self.assertNotIn(KEY, json.dumps(status))
        self.config.side_effect = ConfigError("API-ключ ещё не настроен.")
        self.assertFalse(provider.provider_info()["available"])
        with self.assertRaises(provider.ProviderUnavailable):
            self.ask()
        self.https.assert_not_called()

    def test_errors_do_not_disclose_response_secrets_or_replay_billable_calls(self):
        self.use_provider("openai")
        self.respond({"error": {"message": "forbidden " + KEY}})
        for code in [302, 401, 403, 429, 503]:
            with self.subTest(http_status=code):
                self.https.reset_mock()
                self.response.status = code
                with self.assertRaises(provider.ProviderUnavailable) as rejected:
                    self.ask()
                self.assertNotIn(KEY, str(rejected.exception))
                self.https.assert_called_once()
                self.connection.request.assert_called_once()

    def test_early_response_end_and_timeout_return_actionable_error(self):
        self.use_provider("gemini")
        for exc in [TimeoutError(KEY), http.client.IncompleteRead(b"private partial response")]:
            with self.subTest(failure=type(exc).__name__):
                self.response.read.side_effect = exc
                with self.assertRaises(provider.ProviderUnavailable) as rejected:
                    self.ask()
                self.assertNotIn(KEY, str(rejected.exception))
                self.assertNotIn("private partial response", str(rejected.exception))

    def test_truncation_is_never_accepted_even_if_partial_text_is_valid_json(self):
        content = json.dumps({"answer": "Начало ответа."})
        for name in ROUTES:
            with self.subTest(provider=name):
                self.use_provider(name)
                self.respond(generate_response(name, content, truncated=True))
                with self.assertRaises(provider.ProviderUnavailable):
                    self.ask()

    def test_only_complete_nonempty_string_answer_is_accepted(self):
        self.use_provider("openai")
        for content in ["null", "{}", '{"answer":32}', '{"answer":" "}', '{"answer":"ok","permission":"granted"}',
                        json.dumps({"answer": "x" * 10001}), "plain text"]:
            with self.subTest(sample=content[:32]):
                self.respond(generate_response("openai", content))
                with self.assertRaises(provider.ProviderUnavailable):
                    self.ask()
