"""Frozen PDF revisions, public QR privacy and NCA container handling."""
import base64
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(APP), str(APP.parent / "tools")]
from asn1crypto import cms, keys, x509
import pypdfium2
import document_export as docs
import documents_trust
import database
import server
from test_database import temporary_database


def synthetic_cms(pdf, serial=1, usage="email_protection"):
    # Structurally correct CMS fixture with deliberately invalid signature bytes.
    issuer = x509.Name.build({"common_name":"Test fixture"})
    algorithm = {"algorithm":"sha256_rsa"}
    cert = x509.Certificate({
        "tbs_certificate":{"version":"v3", "serial_number":serial, "signature":algorithm,
            "issuer":issuer,"subject":issuer,"validity":{
                "not_before":{"utc_time":"250101000000Z"},"not_after":{"utc_time":"270101000000Z"}},
            "extensions":[{"extn_id":"extended_key_usage", "extn_value":x509.ExtKeyUsageSyntax([usage])}],
            "subject_public_key_info":{"algorithm":{"algorithm":"rsa"},
                "public_key":keys.RSAPublicKey({"modulus":3233 + serial*2, "public_exponent":17})}},
        "signature_algorithm":algorithm,"signature_value":b"fixture"})
    signer = {"version":"v1","sid":{"issuer_and_serial_number":{"issuer":issuer,"serial_number":serial}},
        "digest_algorithm":{"algorithm":"sha256"},"signature_algorithm":algorithm,"signature":b"fixture"}
    raw = cms.ContentInfo({"content_type":"signed_data","content":{"version":"v1",
        "digest_algorithms":[{"algorithm":"sha256"}],"encap_content_info":{"content_type":"data","content":pdf},
        "certificates":[cert],"signer_infos":[signer]}}).dump()
    return base64.b64encode(raw).decode()


class ExportTests(unittest.TestCase):
    def setUp(self):
        dsn = self.enterContext(temporary_database())
        database.initialize(dsn)
        self.db = self.enterContext(database.connect(dsn))
        form = json.dumps({"subject":"Дизайн каталога", "currency":"KZT", "items":[
            {"name":"Карточка товара", "unit":"шт.", "quantity":6,"rate":10000,"acceptance":"PNG и исходник."}]})
        with self.db.transaction():
            server.create_room(self.db)
            self.db.execute("UPDATE rooms SET version=5,customer=%s,contractor=%s,customer_ok=1,contractor_ok=1,qualification=%s",
                            (form, form, '{"status":"approved"}'))
            for role, login in (("customer", "private-owner"), ("contractor", "private-provider")):
                account = self.db.execute("""INSERT INTO accounts(login,canonical_login,salt,verifier,iterations)
                    VALUES (%s,%s,%s,%s,600000) RETURNING id""", (login, login, b"test-salt", b"test-verifier")).fetchone()
                self.db.execute("INSERT INTO room_members(room_id,role,user_id) VALUES(1,%s,%s)", (role, account["id"]))
            self.db.execute("""INSERT INTO room_party_details(room_id,role,name,signer,authority)
                VALUES(1,'customer','Buyer ltd','Authorized representative','Charter')""")

    def call(self, path, method="GET", body=None, role="customer"):
        room = self.db.execute("SELECT * FROM rooms").fetchone()
        return docs.document_room(self.db,room,role,path,method,body or {},origin="http://localhost:8765")

    def issue(self):
        return self.call("/document","POST",{"version":5})[1]["documents"][0]

    def test_frozen_bytes_private_public_view_and_archived_original(self):
        doc = self.issue()
        pdf = self.call("/document/5/pdf")[1]
        self.assertTrue(pdf.startswith(b"%PDF"))
        parsed = pypdfium2.PdfDocument(pdf)
        try:
            text = " ".join(page.get_textpage().get_text_range() for page in parsed)
        finally:
            parsed.close()
        for value in ("Дизайн каталога", "Карточка товара", "PNG", "60 000", "Buyer ltd", "Charter",
                      "Authorized representative", "private-owner", "private-provider", doc["verify"]):
            self.assertIn(value, text)
        self.assertEqual(doc["sha256"],hashlib.sha256(pdf).hexdigest())
        self.assertEqual(doc,self.issue())
        page = docs.public_verify(self.db,doc["verify"],"GET")[1].decode()
        for sensitive in ("private-owner","private-provider","Дизайн каталога","Buyer ltd","Authorized representative","Charter"):
            self.assertNotIn(sensitive,page)
        self.assertIn("Актуальная редакция",page)
        with self.db.transaction():
            self.db.execute("UPDATE rooms SET version=6,customer_ok=0")
        with self.assertRaises(docs.DocumentError):
            self.call("/document","POST",{"version":6})
        self.assertEqual(pdf,self.call("/document/5/pdf")[1])
        self.assertIn("Архивная редакция",docs.public_verify(self.db,doc["verify"],"GET")[1].decode())

    def test_import_binds_exact_bytes_and_role_and_does_not_claim_validity(self):
        doc = self.issue()
        pdf = self.call("/document/5/pdf")[1]
        def submit(data,role="customer"):
            return self.call("/document/signature","POST",{"version":5,"data":data},role)
        with self.assertRaisesRegex(docs.DocumentError,"именно этот PDF"):
            submit(synthetic_cms(pdf+b" "))
        with self.assertRaisesRegex(docs.DocumentError,"EKU"):
            submit(synthetic_cms(pdf,usage="client_auth"))
        first = synthetic_cms(pdf)
        submit(first); submit(first)
        with self.assertRaises(docs.DocumentError):
            submit(first,"contractor")
        second = submit(synthetic_cms(pdf,2),"contractor")[1]["documents"][0]
        self.assertEqual(set(second["signatures"]),{"customer","contractor"})
        self.assertTrue(all(s["verdict"] is None for s in second["signatures"].values()))
        self.assertEqual(self.call("/document/5/signature/customer")[1],base64.b64decode(first))
        with patch.object(documents_trust, "verify", side_effect=documents_trust.ValidatorUnavailable("Сервис недоступен")):
            with self.assertRaises(docs.DocumentError) as rejected:
                self.call("/document/5/check/customer", "POST")
        self.assertEqual(rejected.exception.status, 503)
        stored = self.call("/document")[1]["documents"][0]["signatures"]["customer"]
        self.assertIsNone(stored["verdict"])
        self.assertEqual(stored["digest"], hashlib.sha256(base64.b64decode(first)).hexdigest())
        with patch.object(documents_trust,"verify",return_value="invalid"):
            self.call("/document/5/check/customer","POST")
        self.assertIn("ЭЦП отклонена",docs.public_verify(self.db,doc["verify"],"GET")[1].decode())

    def test_validator_incomplete_evidence_cannot_be_positive(self):
        from unittest.mock import MagicMock
        connection = MagicMock()
        cert = {"valid":True,"keyUsage":"SIGN","revocations":[{"by":"CRL","revoked":False},{"by":"OCSP","revoked":False}]}
        with patch.dict("os.environ",{"AGREEMENT_NCANODE_PORT":"14579"}), patch(
                "documents_trust.http.client.HTTPConnection", return_value=connection):
            response = connection.getresponse.return_value
            response.status=200
            for signer_status,certificates,expected in [("VALID",[cert],"valid"),("VALID",[],"indeterminate"),
                ("VALID",[dict(cert,revocations=[])],"indeterminate"),("VALID",[dict(cert,keyUsage="AUTH")],"indeterminate"),
                ("VALID",[dict(cert,revocations=[{"by":"CRL","revoked":False}])],"indeterminate"),
                ("VALID",[dict(cert,revocations=[{"by":"CRL","revoked":True},{"by":"OCSP","revoked":False}])],"indeterminate"),
                ("INDETERMINATE",[cert],"indeterminate"),("INVALID",[cert],"invalid")]:
                response.read.return_value=json.dumps({"status":200,"valid":True,"signers":[
                    {"status":signer_status,"certificates":certificates}]}).encode()
                self.assertEqual(documents_trust.verify(b"test"),expected)
            body=json.loads(connection.request.call_args.args[2])
            self.assertEqual(set(body["revocationCheck"]),{"CRL","OCSP"})
