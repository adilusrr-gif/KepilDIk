"""Provider contract tests. HTTP and HTTPS transports terminate in-process."""

import http.client
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import manager_provider as provider
from llm_config import ConfigError, MissingConfig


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
        self.enterContext(patch.dict(os.environ, {"AI_PROVIDER": ""}))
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


class LocalRoomModel(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"AI_PROVIDER": ""}))
        self.cloud = self.enterContext(patch.object(provider, "resolve_config", side_effect=MissingConfig("нет ключа")))
        self.enterContext(patch.object(provider, "_discovery_expires", 0.0))
        self.enterContext(patch.object(provider, "_ollama_available", False))
        self.enterContext(patch.object(http.client, "HTTPSConnection", side_effect=AssertionError("unexpected cloud call")))
        self.http = self.enterContext(patch.object(http.client, "HTTPConnection"))
        self.conn = self.http.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.tags = {"models": [{"name": "bge-m3:latest"}, {"name": "qwen2.5:7b"}]}

    def responses(self, *values):
        self.response.read.side_effect = [json.dumps(value, ensure_ascii=False).encode() for value in values]

    def test_discovers_once_then_uses_only_loopback_and_validates_answer_schema(self):
        self.responses(self.tags, {"done": True, "done_reason": "stop",
                                   "message": {"content": '{"answer":"Обсуждается редакция 4."}'}})
        info = provider.provider_info()
        self.assertEqual(info, {"available": True, "id": "ollama", "local": True, "label": "Qwen2.5 7B"})
        self.assertEqual(provider.provider_info(), info)
        self.assertFalse(provider.cloud_provider_info()["available"])
        self.assertEqual(provider.answer_ai({"customer_rate": 8000}, [], QUESTION), "Обсуждается редакция 4.")
        self.assertEqual([c.args for c in self.http.call_args_list], [("127.0.0.1", 11434)] * 2)
        self.assertLess(self.http.call_args_list[-1].kwargs["timeout"], 135)
        self.assertEqual([c.args for c in self.conn.request.call_args_list], [("GET", "/api/tags"), ("POST", "/api/chat")])
        request = self.conn.request.call_args_list[-1]
        self.assertNotIn("Authorization", request.kwargs["headers"])
        data = json.loads(request.kwargs["body"])
        self.assertEqual(data["model"], "qwen2.5:7b")
        self.assertEqual(data["format"], provider.ANSWER_SCHEMA)
        self.assertFalse(data["stream"])
        self.assertIn(QUESTION, data["messages"][-1]["content"])
        self.assertIn('"customer_rate":8000', data["messages"][-1]["content"])
        self.assertEqual(data["messages"][0]["role"], "system")

    def test_only_missing_cloud_configuration_allows_automatic_local_selection(self):
        self.cloud.side_effect = ConfigError("Ошибка настроенного облачного провайдера.")
        self.assertFalse(provider.provider_info()["available"])
        with self.assertRaisesRegex(provider.ProviderUnavailable, "облачного"):
            provider.provider_session()
        self.http.assert_not_called()
        with patch.dict(os.environ, {"AI_PROVIDER": "ollama"}):
            self.responses(self.tags)
            self.assertEqual(provider.provider_session()[0], "ollama")
            self.assertFalse(provider.cloud_provider_info()["available"])

    def test_missing_model_and_recovery_after_cache_expiration(self):
        self.responses({"models": [{"name": "bge-m3:latest"}]}, self.tags)
        with patch.object(provider.time, "monotonic", return_value=100):
            self.assertFalse(provider.provider_info()["available"])
            with self.assertRaises(provider.ProviderUnavailable):
                provider.provider_session()
        with patch.object(provider.time, "monotonic", return_value=116):
            self.assertTrue(provider.provider_info()["local"])
        self.assertEqual(self.conn.request.call_count, 2)

    def test_failed_generation_is_not_retried_and_does_not_disable_the_rules(self):
        self.responses(self.tags)
        _, ask = provider.provider_session()
        for reply in (
            {"done": True, "done_reason": "length", "message": {"content": '{"answer":"часть"}'}},
            {"done": True, "done_reason": "stop", "message": {"content": '{"answer":123}'}},
        ):
            with self.subTest(reply=reply), self.assertRaises(provider.ProviderUnavailable):
                self.responses(reply)
                ask({}, [], QUESTION)
        self.response.read.side_effect = TimeoutError()
        with self.assertRaisesRegex(provider.ProviderUnavailable, "по правилам"):
            ask({}, [], QUESTION)
        self.assertEqual(self.conn.request.call_count, 4)

    def test_oversized_context_is_rejected_before_generation(self):
        self.responses(self.tags)
        _, ask = provider.provider_session()
        with self.assertRaisesRegex(provider.ProviderUnavailable, "окно локальной"):
            ask({"условия": "漢" * 11500}, [], QUESTION)
        self.assertEqual(self.conn.request.call_count, 1)

    def test_exact_proposal_totals_are_attributed_and_the_model_adds_its_own_question(self):
        question = "Назови обе предложенные итоговые суммы за шесть карточек. Составь вопрос исполнителю."
        context = {"currency": "KZT", "customer": {"proposed_amount": 48000}, "contractor": {"proposed_amount": 60000}}
        comment = "Какую из предложенных цен вы готовы подтвердить?"
        self.responses(self.tags)
        _, ask = provider.provider_session()
        with patch.object(provider, "structured_result", return_value={"answer": comment}) as generate:
            reply = ask(context, [], question)
            self.assertIn("Предложение заказчика по договору — 48 000 ₸.", reply)
            self.assertIn("Предложение исполнителя по договору — 60 000 ₸.", reply)
            self.assertIn("пока не подтвердили", reply)
            self.assertTrue(reply.endswith(comment))
            generate.assert_called_once()
            _, messages, _, schema, budget = generate.call_args.args
            self.assertEqual(schema, provider.ANSWER_SCHEMA)
            self.assertLessEqual(budget, 250)
            self.assertIn(question, messages[0]["content"])
            self.assertNotIn("48000", messages[0]["content"])
            self.assertNotIn("60000", messages[0]["content"])
        with patch.object(provider, "structured_result", return_value={"answer": comment}):
            button = "Какие суммы предложили заказчик и исполнитель? Какую сумму они уже подтвердили?"
            for wording in (button, "Какая сумма договора?", "Сколько стоит этот заказ?"):
                with self.subTest(wording=wording):
                    self.assertEqual(ask(context, [], wording), reply)
        for bad in ("Предлагаются 480,000 KZT и 600,000 KZT.", "Стороны предлагают 480000 и 600000.",
                    "Цена — четыреста восемьдесят тысяч."):
            with self.subTest(bad=bad), patch.object(provider, "structured_result", return_value={"answer": bad}):
                with self.assertRaises(provider.ProviderUnavailable):
                    ask(context, [], question)

    def test_compound_total_question_also_includes_verified_acceptance_dimensions(self):
        item = {"name": "Обложка", "quantity": 1, "unit": "шт.", "rate": 8000, "acceptance": "PNG 1200×1200"}
        context = {"currency": "KZT", "role": "customer", "customer": {"proposed_amount": 8000, "items": [item]},
                   "contractor": {"proposed_amount": 10000}, "jointly_confirmed_amount": None}
        self.responses(self.tags)
        _, ask = provider.provider_session()
        question = "Какая общая сумма договора и в каком формате сдать работу?"
        with patch.object(provider, "structured_result", return_value={"answer": "Заказчик ожидает PNG 1200×1200."}) as model:
            result = ask(context, [], question)
            self.assertIn("8 000 ₸", result)
            self.assertIn("PNG 1200×1200", result)
            self.assertIn("PNG 1200×1200", model.call_args.args[1][0]["content"])

    def test_item_rates_and_advance_are_not_treated_as_joint_proposal_totals(self):
        context = {"currency": "KZT", "customer": {"proposed_amount": 48000, "items": [
            {"name": "Карточка", "rate": 8000, "quantity": 6}]}, "contractor": {"proposed_amount": 60000}}
        self.responses(self.tags)
        _, ask = provider.provider_session()
        with patch.object(provider, "structured_result", return_value={"prices": ["customer_rate_1"],
                                                                       "answer": "Это предложение заказчика."}):
            rate = ask(context, [], "Какая ставка заказчика за одну карточку?")
            self.assertIn("Ставка заказчика за единицу по позиции «Карточка» — 8 000 ₸.", rate)
            self.assertNotIn("48 000", rate)
        with patch.object(provider, "structured_result", return_value={"prices": ["customer_rate_1"],
                                                                       "answer": "Ставка 80 000 ₸."}):
            self.assertEqual(ask(context, [], "Какая ставка заказчика?"),
                             "Ставка заказчика за единицу по позиции «Карточка» — 8 000 ₸.")
        with patch.object(provider, "structured_result", return_value={"prices": [], "answer": "Размер аванса пока не указан."}):
            self.assertEqual(ask(context, [], "Какая общая сумма аванса?"), "Размер аванса пока не указан.")
        with patch.object(provider, "structured_result", return_value={"prices": ["unknown"], "answer": "Это предложение."}):
            with self.assertRaises(provider.ProviderUnavailable):
                ask(context, [], "Какая ставка заказчика?")

    def test_payment_deadline_keeps_days_and_colloquial_price_uses_verified_facts(self):
        item = {"name": "Карточка", "quantity": 6, "rate": 10000, "unit": "шт.",
                "acceptance": "Оплата в течение 10 дней после приёмки."}
        context = {"currency": "KZT", "contractor": {"items": [item], "proposed_amount": 60000}}
        self.responses(self.tags)
        _, ask = provider.provider_session()
        deadline = "Оплата в течение 10 дней после приёмки."
        with patch.object(provider, "structured_result", return_value={"answer": deadline}) as model:
            self.assertEqual(ask(context, [], "Через сколько дней после приёмки производится оплата?"), deadline)
            self.assertEqual(model.call_args.args[3], provider.ANSWER_SCHEMA)
        with patch.object(provider, "structured_result", return_value={
            "answer": "Это сумма предложения исполнителя.", "prices": ["contractor_line_1"]
        }):
            self.assertIn("60 000 ₸", ask(context, [], "Во сколько обойдутся шесть карточек по предложению исполнителя?"))

    def test_unsolicited_invented_prices_are_rejected_in_general_model_answers(self):
        self.responses(self.tags)
        _, ask = provider.provider_session()
        with patch.object(provider, "structured_result", return_value={"answer": "Ставка заказчика — 480000."}):
            with self.assertRaises(provider.ProviderUnavailable):
                ask({}, [], QUESTION)
        expected = "Стоимость пока обсуждается. Нужен PNG 1200×1200 и исходник."
        result = {"answer": "Заказчик предложил 480000 KZT. Нужен PNG 1200×1200 и исходник."}
        with patch.object(provider, "structured_result", return_value=result):
            self.assertEqual(ask({}, [], "Что нужно сдать?"), "Нужен PNG 1200×1200 и исходник.")
        with patch.object(provider, "structured_result", return_value={"answer": expected}):
            self.assertEqual(ask({}, [], "Из чего состоит сценарий приёмки?"), expected)
