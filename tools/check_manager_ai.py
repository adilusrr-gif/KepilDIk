"""Opt-in, billable API smoke test using a temporary, synthetic order."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from demo_sessions import DemoSessions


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
    reply = request(buyer + "/manager", "POST", {
        "version": version, "request_id": "live-demo", "use_ai": True, "provider": provider["id"],
        "question": "Назови обе предложенные итоговые суммы за шесть карточек полными числами в тенге. Составь короткий вопрос исполнителю, чтобы согласовать цену.",
    })["messages"][-1]
    seconds = time.monotonic() - start
    print(reply["answer"], flush=True)
    numbers = re.sub(r"(?<=\d)[\s\u202f]+(?=\d)", "", reply["answer"])
    if reply["mode"] != "ai" or not all(n in numbers for n in ("48000", "60000")):
        raise AssertionError("В ответе модели не нашлись обе суммы из контрольного заказа.")
    if request(buyer) != before or request(vendor + "/manager")["messages"][-1]["id"] != reply["id"]:
        raise AssertionError("Нарушено общее состояние комнаты.")
    print(f"Реальный ответ модели за {seconds:.1f} с. Обе суммы верны, ответ общий, условия сохранены.")


if __name__ == "__main__":
    script = Path(__file__).resolve().parents[1] / "app" / "server.py"
    with tempfile.TemporaryDirectory() as temp:
        child = subprocess.Popen([sys.executable, str(script), "--db", str(Path(temp) / "test.db"), "--port", "0"],
                                 cwd=temp, stdout=subprocess.PIPE, text=True)
        try:
            check(child)
        except HTTPError as exc:
            with exc:
                raise SystemExit(f"HTTP {exc.code}: " + json.load(exc).get("error", "Ошибка проверки.")) from None
        finally:
            child.terminate()
            child.wait(timeout=5)
            child.stdout.close()
