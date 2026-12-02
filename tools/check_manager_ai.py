"""Exercise the actual room model with a temporary synthetic order. Cloud providers may bill."""

import json
import re
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from demo_sessions import DemoSessions, start_demo_server
from test_database import temporary_database


def check(server):
    origin = server.stdout.readline().strip()
    if not origin.startswith("http://127.0.0.1:"):
        raise RuntimeError("Временный сервер не запустился.")

    sessions = DemoSessions(origin)
    def request(path, method="GET", value=None):
        body = None if value is None else json.dumps(value).encode()
        req = Request(origin + path, body, sessions.headers(path), method=method)
        with urlopen(req, timeout=135) as response:
            return json.load(response)

    invitation = request("/api/rooms", "POST", {})
    sessions.accept(invitation)
    buyer, vendor = ["/api" + invitation[key] for key in ("customer_url", "contractor_url")]
    version = request(buyer)["version"]
    for path, rate in ((buyer, 8000), (vendor, 10000)):
        form = {"subject": "Карточки товаров", "currency": "KZT", "items": [
            {"name": "Карточка", "quantity": 6, "rate": rate, "unit": "шт.", "acceptance": "Переданы PNG и исходник."}
        ]}
        version = request(path, "PUT", {"form": form, "version": version})["version"]

    before = request(buyer)
    provider = request(buyer + "/manager")["provider"]
    if not provider["available"]:
        raise SystemExit(provider.get("reason") or "Для проверки нужен серверный API-ключ.")
    start = time.monotonic()
    payload = {
        "version": version, "request_id": "live-demo", "use_ai": True, "provider": provider["id"],
        "question": "Назови обе предложенные итоговые суммы за шесть карточек полными числами в тенге. Составь короткий вопрос исполнителю, чтобы согласовать цену.",
    }
    reply = request(buyer + "/manager", "POST", payload)["messages"][-1]
    seconds = time.monotonic() - start
    print(reply["answer"], flush=True)
    amounts = {
        int(re.sub(r"\D", "", literal))
        for literal in re.findall(r"(?<!\d)\d{1,3}(?:[ ,\u00a0\u202f]\d{3})+(?!\d)|\d+", reply["answer"])
    }
    if reply["mode"] != "ai" or reply["provider"] != provider["id"] or not {48000, 60000} <= amounts:
        raise AssertionError("В ответе модели не нашлись обе суммы из контрольного заказа.")
    if request(buyer) != before or request(vendor + "/manager")["messages"][-1]["id"] != reply["id"]:
        raise AssertionError("Нарушено общее состояние комнаты.")
    replay = request(buyer + "/manager", "POST", payload)["messages"]
    if replay != [reply]:
        raise AssertionError("Повтор изменил историю вопросов.")
    print(f"{provider['label']} — {seconds:.1f} с. Обе суммы верны, ответ общий, условия сохранены.", flush=True)
    if provider["id"] == "ollama":
        start = time.monotonic()
        acceptance = request(vendor + "/manager", "POST", {
            **payload, "request_id": "live-acceptance",
            "question": "В каком формате и какие файлы заказчик ожидает при сдаче по нашим условиям?",
        })["messages"][-1]
        print(acceptance["answer"], flush=True)
        answer = acceptance["answer"].casefold()
        if acceptance["mode"] != "ai" or "png" not in answer or "исход" not in answer:
            raise AssertionError("Ответ о приёмке пропускает формат или исходные файлы.")
        print(f"Критерии приёмки верны, ответ за {time.monotonic() - start:.1f} с.", flush=True)
        start = time.monotonic()
        deadline = request(buyer + "/manager", "POST", {
            **payload, "request_id": "live-deadline",
            "question": "Какая календарная дата сдачи зафиксирована в этом договоре?",
        })["messages"][-1]
        print(deadline["answer"], flush=True)
        answer = deadline["answer"].casefold()
        if deadline["mode"] != "ai" or not re.search(r"не\s+|нет\b|отсутств|уточн|неизвест", answer):
            raise AssertionError("Модель не отметила, что в договоре отсутствует дата сдачи.")
        if re.search(r"\b\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\b|\b\d{1,2}\s+(?:январ|феврал|март|апрел|мая|июн|июл|август|сентябр|октябр|ноябр|декабр)", answer):
            raise AssertionError("В ответе появилась календарная дата, отсутствующая в условиях.")
        print(f"Отсутствие срока распознано за {time.monotonic() - start:.1f} с.", flush=True)

        for path, role in ((buyer, "customer"), (vendor, "contractor")):
            form = request(path)[role]
            form["items"][0]["acceptance"] += " Обе стороны предусмотрели оплату в течение 10 дней после приёмки."
            version = request(path, "PUT", {"form": form, "version": version})["version"]
        before = request(buyer)
        cases = (
            ("live-payment-timing", "Через сколько дней после приёмки по этому договору производится оплата?",
             (r"\b(?:10|десят[ьи])\s+дн", r"при[её]мк"), "Срок оплаты"),
            ("live-conversation-price", "Во сколько обойдутся шесть карточек по предложению исполнителя?",
             (r"(?<!\d)60[ \u00a0\u202f]?000\s*(?:₸|тенге\b|KZT\b)", r"исполнител"), "Сумма исполнителя"),
        )
        for key, question, expected, label in cases:
            message = {**payload, "request_id": key, "question": question, "version": version}
            start = time.monotonic()
            history = request(buyer + "/manager", "POST", message)["messages"]
            elapsed = time.monotonic() - start
            reply = history[-1]
            print(reply["answer"], flush=True)
            if (reply["mode"] != "ai" or reply["provider"] != "ollama" or reply["version"] != version
                    or not all(re.search(pattern, reply["answer"], re.I) for pattern in expected)):
                raise AssertionError(f"{label}: ответ не соответствует текущей редакции.")
            if request(buyer + "/manager", "POST", message)["messages"] != history:
                raise AssertionError("Повтор изменил историю вопросов.")
            print(f"{label} — проверено за {elapsed:.1f} с.", flush=True)
        if request(buyer) != before or request(vendor + "/manager")["messages"] != request(buyer + "/manager")["messages"]:
            raise AssertionError("Состояние редакции или общая история изменились.")


if __name__ == "__main__":
    with temporary_database() as dsn:
        child = start_demo_server(dsn)
        try:
            check(child)
        except HTTPError as exc:
            with exc:
                raise SystemExit(f"HTTP {exc.code}: " + json.load(exc).get("error", "Ошибка проверки.")) from None
        finally:
            child.terminate()
            child.wait(timeout=5)
            child.stdout.close()
