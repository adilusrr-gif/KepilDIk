"""Two independent accounts for acceptance checks against an isolated test database."""
import json
import secrets
from urllib.request import Request, urlopen

# The synthetic demonstration accounts accept this specific edition.
DEMO_TERMS_VERSION = "2026-12-02"

class DemoSessions:
    def __init__(self, origin):
        self.origin = origin
        self.contractor_paths = set()
        self.buyer_cookie = self.register("demo-buyer")
        self.vendor_cookie = self.register("demo-provider")

    def register(self, login):
        body = json.dumps({"login": login, "password": secrets.token_urlsafe(24),
                           "accepted_terms_version": DEMO_TERMS_VERSION}).encode()
        request = Request(self.origin + "/api/auth/register", body, {"Content-Type": "application/json"})
        with urlopen(request, timeout=8) as response:
            return response.headers["Set-Cookie"].split(";", 1)[0]

    def accept(self, urls):
        path = "/api" + urls["contractor_url"]
        request = Request(self.origin + path + "/join", b"{}",
                          {"Content-Type": "application/json", "Cookie": self.vendor_cookie})
        with urlopen(request, timeout=5) as response:
            assert json.load(response)["role"] == "contractor"
        self.contractor_paths.add(path)

    def headers(self, path):
        contractor = any(path == root or path.startswith(root + "/") for root in self.contractor_paths)
        return {"Content-Type": "application/json", "Cookie": self.vendor_cookie if contractor else self.buyer_cookie}
