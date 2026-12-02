"""Compare two work proposals and build the terms both sides supplied identically."""

from collections import defaultdict
from typing import Literal, TypedDict


_MAX_EXACT_INTEGER = 2**53 - 1  # The web client displays JSON numbers.
_FIELDS: dict[Literal["quantity", "unit", "rate", "acceptance"], str] = {
    "quantity": "количество",
    "unit": "единица измерения",
    "rate": "ставка",
    "acceptance": "критерий приёмки",
}


class ComparedItem(TypedDict):
    name: str
    quantity: int | None
    unit: str
    rate: int | None
    acceptance: str
    total: int | None
    status: str
    customer: dict | None
    contractor: dict | None


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _integer(value, minimum):
    if type(value) is int and minimum <= value <= _MAX_EXACT_INTEGER:
        return value
    return None


def _index_items(proposal, side, issues):
    index = defaultdict(list)
    items = proposal.get("items")
    if not isinstance(items, list) or not items:
        issues.append(f"{side}: добавьте хотя бы одну работу.")
        return index
    for number, entry in enumerate(items, 1):
        name = _text(entry.get("name")) if isinstance(entry, dict) else ""
        if not name:
            issues.append(f"{side}, строка {number}: укажите название работы.")
            continue
        index[name].append({
            "name": name,
            "quantity": _integer(entry.get("quantity"), 1),
            "unit": _text(entry.get("unit")),
            "rate": _integer(entry.get("rate"), 0),
            "acceptance": _text(entry.get("acceptance")),
        })
    return index


def _one_item(items, side, name, issues):
    if not items:
        issues.append(f"«{name}»: {side} не указал эту работу.")
    elif len(items) > 1:
        issues.append(f"«{name}»: {side} указал {len(items)} одноимённых строк. Уточните названия строк.")
    else:
        return items[0]
    return None


def _compare_item(name, customer_rows, contractor_rows, issues):
    left = _one_item(customer_rows, "заказчик", name, issues)
    right = _one_item(contractor_rows, "исполнитель", name, issues)
    row = ComparedItem(name=name, quantity=None, rate=None, unit="", acceptance="",
                       total=None, status="disputed", customer=left, contractor=right)
    if left is None or right is None:
        return row

    before = len(issues)
    for field, label in _FIELDS.items():
        a, b = left[field], right[field]
        missing = [side for side, value in (("заказчик", a), ("исполнитель", b))
                   if value is None or value == ""]
        if missing:
            hint = {"quantity": " (целое число от 1)", "rate": " (целое число от 0)"}.get(field, "")
            issues.append(f"«{name}», {label}{hint}: проверьте поле у стороны «{', '.join(missing)}».")
        elif a != b:
            issues.append(f"«{name}», {label}: заказчик — «{a}», исполнитель — «{b}».")
        else:
            row[field] = a
    quantity, rate = row["quantity"], row["rate"]
    if len(issues) == before and quantity is not None and rate is not None:
        total = quantity * rate
        if total > _MAX_EXACT_INTEGER:
            issues.append(f"«{name}»: сумма строки превышает диапазон точного отображения.")
        else:
            row["status"] = "matched"
            row["total"] = total
    return row


def draft(customer: dict, contractor: dict) -> dict:
    """Return ready only when both proposals completely agree; no semantic guessing."""
    customer = customer if isinstance(customer, dict) else {}
    contractor = contractor if isinstance(contractor, dict) else {}
    issues = []
    first = _text(customer.get("subject"))
    second = _text(contractor.get("subject"))
    subject = first if first == second else ""
    if not first or not second:
        sides = [side for side, value in (("заказчик", first), ("исполнитель", second)) if not value]
        issues.append(f"Укажите предмет работ: {', '.join(sides)}.")
    elif first != second:
        issues.append(f"Предмет работ различается: заказчик — «{first}», исполнитель — «{second}».")

    currency = "KZT"
    for side, proposal in (("Заказчик", customer), ("Исполнитель", contractor)):
        submitted = _text(proposal.get("currency")).upper()
        if submitted != "KZT":
            issues.append(f"{side}: укажите ставку в KZT (сейчас «{submitted or 'не указано'}»).")
            currency = ""

    left = _index_items(customer, "Заказчик", issues)
    right = _index_items(contractor, "Исполнитель", issues)
    scope = [_compare_item(name, left.get(name, []), right.get(name, []), issues)
             for name in sorted(left.keys() | right.keys())]
    criteria = [f"{row['name']}: {row['acceptance']}" for row in scope if row["acceptance"]]
    amount = None
    if not issues:
        total = sum(line_total for row in scope if (line_total := row["total"]) is not None)
        if total <= _MAX_EXACT_INTEGER:
            amount = total
        else:
            issues.append("Общая сумма превышает диапазон точного отображения.")
    return dict(subject=subject, scope=scope, criteria=criteria, amount=amount,
                currency=currency, issues=issues, status="needs_review" if issues else "ready")
