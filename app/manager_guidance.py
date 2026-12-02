"""Role-specific assistance derived from the current room revision."""

import re


PARTIES = {"customer": "заказчик", "contractor": "исполнитель"}
QUALIFICATION = {
    "empty": ("Заявка исполнителя пока пуста.",
              "Ожидайте заявку исполнителя. Пока можно подготовить своё предложение.",
              "Укажите специализацию и приложите образец работы или опишите пример для заказчика."),
    "submitted": ("Заявка исполнителя на рассмотрении.",
                  "Проверьте пример работы. В разделе допуска одобрите заявку или запросите уточнение.",
                  "Ожидайте решения заказчика по заявке. Пока можно уточнить условия работ."),
    "changes_requested": ("Заказчик запросил уточнение по заявке.",
                          "Дождитесь обновлённого подтверждения от исполнителя и проверьте его.",
                          "Откройте комментарий заказчика и дополните заявку в разделе допуска."),
    "approved": ("Исполнитель допущен к этому заказу.", "", ""),
}


def _money(value):
    return f"{value:,}".replace(",", " ") + " ₸"


def _qualification(state):
    summary, customer, contractor = QUALIFICATION[state["qualification"]["status"]]
    return summary, customer if state["role"] == "customer" else contractor


def guide(state):
    """Give the viewer actionable next steps, including work possible while waiting."""
    revision = state["version"]
    terms = state["draft"]
    if state["status"] == "agreed":
        return {"summary": f"Обе стороны подтвердили редакцию {revision} на {_money(terms['amount'])}.",
                "steps": ["Сохраните согласованные условия через «Печать / PDF».",
                          "При сдаче работ сверьте результат с критериями этой редакции."]}

    status, qualification_step = _qualification(state)
    steps = [qualification_step] if qualification_step else []
    role = state["role"]
    other = "contractor" if role == "customer" else "customer"
    if not state[role]["subject"] or not state[role]["items"]:
        steps.append("Заполните предмет, перечень работ, критерии и ставки. Сохраните своё предложение.")
    elif not state[other]["subject"] or not state[other]["items"]:
        steps.append(f"Вы сохранили своё предложение. Теперь {PARTIES[other]} может внести свои условия для сравнения.")
    elif terms["issues"]:
        steps.append("Сверьте первое открытое замечание. " + terms["issues"][0])
    elif state["approvals"][role]:
        steps.append(f"Вы подтвердили условия. Теперь эту редакцию должен подтвердить {PARTIES[other]}.")
    elif not qualification_step:
        steps.append(f"Проверьте сумму {_money(terms['amount'])} и подтвердите редакцию {revision}.")
    else:
        steps.append(f"Предложения совпадают на {_money(terms['amount'])}. К подтверждению можно перейти после допуска.")
    return {"summary": f"Редакция {revision}. {status}", "steps": steps}


def _differences(terms):
    """Use each side's own quantity and rate when explaining proposed line totals."""
    rates = {}
    for row in terms["scope"]:
        customer, contractor = row["customer"], row["contractor"]
        if not customer or not contractor:
            continue
        if customer["rate"] == contractor["rate"] or None in (customer["rate"], contractor["rate"]):
            continue
        variants = []
        for role, item in (("customer", customer), ("contractor", contractor)):
            rate, quantity = item["rate"], item["quantity"]
            label = f"{PARTIES[role]} предлагает {_money(rate)} за единицу"
            if quantity is not None:
                label += f" ({quantity} × {_money(rate)} = {_money(quantity * rate)} по позиции)"
            variants.append(label)
        original_issue = f"«{row['name']}», ставка: заказчик — «{customer['rate']}», исполнитель — «{contractor['rate']}»."
        rates[original_issue] = f"«{row['name']}»: " + ", ".join(variants) + "."

    issues = terms["issues"]
    lines = [rates.get(issue, issue) for issue in issues[:4]]
    if len(issues) > 4:
        lines.append(f"Остальные замечания ({len(issues) - 4}) перечислены в проекте условий.")
    return "\n".join(lines)


def _acceptance(terms):
    checks = []
    for row in terms["scope"][:6]:
        if row["acceptance"]:
            qty = f" ({row['quantity']} {row['unit']})" if row["quantity"] and row["unit"] else ""
            checks.append(f"• {row['name']}{qty} — {row['acceptance']}")
        else:
            variants = [f"{PARTIES[role]} — {(row[role] or {}).get('acceptance') or 'требуется уточнение'}"
                        for role in PARTIES]
            checks.append(f"• {row['name']} — согласуйте критерий. " + ", ".join(variants) + ".")
    if not checks:
        return "Сначала добавьте работу и опишите, какой результат получит заказчик и как его проверит."
    if len(terms["scope"]) > len(checks):
        checks.append("Остальные позиции и критерии перечислены в проекте условий.")
    return "Для сверки при сдаче работ:\n" + "\n".join(checks)


def answer_local(state, question):
    """Answer supported questions using local rules; never update a party's decision."""
    query = question.casefold().replace("ё", "е")
    terms = state["draft"]
    if any(word in query for word in ("формулиров", "сформулир", "черновик сообщения")):
        if terms["issues"]:
            return ("Можно отправить второй стороне такой вопрос:\n"
                    "«Предлагаю уточнить следующие условия.\n" + _differences(terms)
                    + "\nКакой вариант внесём в оба предложения?»")
        return (f"Вариант формулировки для обсуждения:\n«Предмет работ — {terms['subject']}. "
                f"Сумма по совпадающим предложениям — {_money(terms['amount'])}. "
                f"При сдаче сверяем результат по следующим пунктам».\n" + _acceptance(terms))
    if any(word in query for word in ("приемк", "критери", "принима", "результат работ")):
        return _acceptance(terms)
    if any(word in query for word in ("спор", "расхож", "разноглас", "цен", "ставк", "сумм", "бюджет", "стоимост")):
        if terms["issues"]:
            return "В общей редакции остаются открытые пункты.\n" + _differences(terms)
        return f"Условия обеих сторон совпадают. Сумма по редакции {state['version']} — {_money(terms['amount'])}."
    if any(word in query for word in ("допуск", "аккредитац", "квалификац")):
        return " ".join(item for item in _qualification(state) if item)
    if any(word in query for word in ("следующ", "дальше", "статус", "что делать", "подтверж", "подтверд")):
        current = guide(state)
        return current["summary"] + "\n" + "\n".join("• " + step for step in current["steps"])
    return ("Локальный помощник может разобрать цену, спорные условия, критерии приёмки, "
            "допуск и следующий шаг по этому заказу. Выберите тему или нажмите один из готовых вопросов.")


_ROOM_LINK = re.compile(r"(?i)(?:https?://[^\s/]+)?/(?:api/)?room/[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])")
_ENCODED = re.compile(r"(?<![\w-])(?:[A-Za-z0-9_-]{43}|[A-Za-z0-9+/_=-]{64,})(?![\w-])")
_CREDENTIAL = re.compile(r"(?i)\b(?:Bearer\s+|sk-(?:ant-)?)[A-Za-z0-9._/-]{8,}")


def _clean(value):
    if not isinstance(value, str):
        return value
    clean = _ROOM_LINK.sub("[ссылка скрыта]", value)
    return _ENCODED.sub("[данные скрыты]", _CREDENTIAL.sub("[ключ скрыт]", clean))


def _proposed_amount(items):
    if not items:
        return None
    total = 0
    for row in items:
        quantity, rate = row["quantity"], row["rate"]
        if type(quantity) is not int or quantity < 1 or type(rate) is not int or rate < 0:
            return None
        total += quantity * rate
    return total


def ai_context(state):
    """Allowlist contract fields without silently truncating. Caller enforces its context limit."""
    terms = state["draft"]
    current = guide(state)
    result = {
        "role": state["role"], "version": state["version"], "status": state["status"],
        "qualification_status": state["qualification"]["status"],
        "approvals": {role: state["approvals"][role] for role in PARTIES},
        "currency": terms["currency"], "matching_terms_amount": terms["amount"],
        "jointly_confirmed_amount": terms["amount"] if state["status"] == "agreed" else None,
        "issues": [_clean(issue) for issue in terms["issues"]],
        "summary": _clean(current["summary"]), "next_steps": [_clean(step) for step in current["steps"]],
    }
    for role in PARTIES:
        form = state[role]
        result[role] = {
            "subject": _clean(form["subject"]), "proposed_amount": _proposed_amount(form["items"]),
            "items": [{key: _clean(item[key]) for key in ("name", "quantity", "unit", "rate", "acceptance")}
                      for item in form["items"]],
        }
    return result
