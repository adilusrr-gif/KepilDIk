"""Explicitly verify an attached CMS using an operator-managed loopback NCANode."""

import base64
import http.client
import json
import os


class ValidatorUnavailable(Exception):
    pass


def configured():
    return bool(os.environ.get("AGREEMENT_NCANODE_PORT"))


def verify(container):
    try:
        port = int(os.environ.get("AGREEMENT_NCANODE_PORT", ""))
        if not 1 <= port <= 65535:
            raise ValueError()
    except ValueError:
        raise ValidatorUnavailable("Администратор должен настроить локальный NCANode с доверенными корнями НУЦ РК.") from None
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        body = json.dumps({"cms": base64.b64encode(container).decode("ascii"), "revocationCheck": ["OCSP", "CRL"]})
        conn.request("POST", "/cms/verify", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read(256*1024+1)
        if response.status != 200 or len(raw) > 256*1024:
            raise ValueError()
        result = json.loads(raw)
        if result["status"] != 200 or type(result["valid"]) is not bool or len(result["signers"]) != 1:
            raise ValueError()
        signer = result["signers"][0]
        if signer.get("status") == "INVALID":
            return "invalid"
        if signer.get("status") != "VALID" or not result["valid"]:
            return "indeterminate"
        certs = signer.get("certificates") or []
        if not certs or certs[0].get("valid") is not True or certs[0].get("keyUsage") != "SIGN":
            return "indeterminate"
        evidence = certs[0].get("revocations") or []
        if {entry.get("by") for entry in evidence} != {"OCSP", "CRL"} or any(
                entry.get("revoked") is not False for entry in evidence):
            return "indeterminate"
        return "valid"
    except (http.client.HTTPException, OSError, ValueError, IndexError, KeyError, TypeError, AttributeError):
        raise ValidatorUnavailable("Достоверный ответ NCANode не получен. Проверьте настройки валидатора и доступ к OCSP/CRL.") from None
    finally:
        conn.close()
