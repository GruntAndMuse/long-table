#!/usr/bin/env python3
"""The Long Table — Phase 0 exit-test rehearsal (test data only).

Walks every Phase 0 flow against a running instance and prints PASS/FAIL
per check. Stdlib only, so it runs anywhere:

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      python3 rehearsal.py http://127.0.0.1:8000

Covers: admin login; admin creates holders; wrong-password refusal;
character create (pending) -> token issue refused while pending -> approve
-> issue token (shown once); character token sign-in; new-context
presentation flagged + holder notified; cross-holder access refused (404);
revoke blocks sign-in and kills the live session; re-issue restores;
admin freeze blocks holder + character, unfreeze restores; CSRF refusal;
login rate limit; TOTP enrol + second-factor login.
"""
import base64
import hashlib
import hmac
import os
import re
import struct
import sys
import time
import urllib.request
import urllib.error
from http.cookiejar import CookieJar

BASE = sys.argv[1].rstrip("/")
ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


class Client:
    def __init__(self, ua="RehearsalClient/1.0", ip=None):
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.ua = ua
        self.ip = ip

    def req(self, method, path, data=None, follow=True):
        url = BASE + path
        body = None
        headers = {"User-Agent": self.ua}
        if self.ip:
            headers["CF-Connecting-IP"] = self.ip
        if data is not None:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        r = urllib.request.Request(url, data=body, headers=headers,
                                   method=method)
        if not follow:
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(self.jar), NoRedirect())
            try:
                resp = opener.open(r)
                return resp.status, resp.read().decode(), resp.headers
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode(), e.headers
        try:
            resp = self.opener.open(r)
            return resp.status, resp.read().decode(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

    def get(self, path):
        return self.req("GET", path)

    def post(self, path, data, follow=True):
        return self.req("POST", path, data=data, follow=follow)


import urllib.parse  # noqa: E402  (used inside Client.req)


def csrf_of(html):
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    return m.group(1) if m else None


def totp(secret_b32, t=None):
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    counter = int((t or time.time()) // 30)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF)
               % 10 ** 6).zfill(6)


def main():
    stamp = str(int(time.time()))
    holder_a = f"rehearsal-a-{stamp}@example.com"
    holder_b = f"rehearsal-b-{stamp}@example.com"
    victim = f"rehearsal-victim-{stamp}@example.com"
    pw = "rehearsal-password-1"

    # --- admin -------------------------------------------------------------
    admin = Client()
    st, html, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                        "password": ADMIN_PW}, follow=False)
    check("admin login redirects", st in (302, 303), f"status={st}")
    st, html, _ = admin.get("/admin")
    check("admin page loads", st == 200 and "Create a holder" in html)
    csrf = csrf_of(html)
    for email in (holder_a, holder_b, victim):
        st, _, _ = admin.post("/admin/holders",
                              {"email": email, "password": pw, "csrf": csrf},
                              follow=False)
        check(f"admin creates holder {email.split('@')[0]}", st in (302, 303))

    # --- holder A login -----------------------------------------------------
    a = Client()
    st, html, _ = a.post("/login", {"email": holder_a, "password": "wrong-pw"},
                         follow=False)
    check("wrong password refused (401)", st == 401, f"status={st}")
    st, html, _ = a.post("/login", {"email": holder_a, "password": pw},
                         follow=False)
    check("holder A login redirects", st in (302, 303), f"status={st}")
    st, html, _ = a.get("/dashboard")
    check("holder A dashboard loads", st == 200 and "Your characters" in html)
    csrf_a = csrf_of(html)

    # CSRF: a state-changing POST without the token is refused.
    st, _, _ = a.post("/characters", {"name": "NoCsrf"}, follow=False)
    check("POST without CSRF token refused (400)", st == 400, f"status={st}")

    # --- character lifecycle -------------------------------------------------
    st, _, hdrs = a.post("/characters",
                         {"name": "Rehearsal Raven", "about": "A test bird.",
                          "csrf": csrf_a}, follow=False)
    check("character create redirects", st in (302, 303), f"status={st}")
    loc = hdrs.get("Location", "")
    cid = re.search(r"/characters/(\d+)", loc).group(1)
    st, html, _ = a.get(f"/characters/{cid}")
    check("character starts pending", "pending" in html)
    csrf_c = csrf_of(html)
    st, _, _ = a.post(f"/characters/{cid}/issue-token", {"csrf": csrf_c},
                      follow=False)
    check("token issue refused while pending (400)", st == 400, f"status={st}")
    st, _, _ = a.post(f"/characters/{cid}/approve", {"csrf": csrf_c},
                      follow=False)
    check("approve redirects", st in (302, 303), f"status={st}")
    st, html, _ = a.post(f"/characters/{cid}/issue-token", {"csrf": csrf_c})
    m = re.search(r'<code class="token">([^<]+)</code>', html)
    check("token shown once at issue", bool(m))
    token1 = m.group(1) if m else ""
    st, html, _ = a.get(f"/characters/{cid}")
    check("token not visible again on detail page", token1 not in html)

    # --- character sign-in ----------------------------------------------------
    bird = Client()
    st, html, _ = bird.post("/character-login", {"token": token1},
                            follow=False)
    check("character token sign-in redirects", st in (302, 303), f"status={st}")
    st, html, _ = bird.get("/character")
    check("character home shows the character",
          st == 200 and "Rehearsal Raven" in html)

    # New context: different client shape + IP -> accepted, holder notified.
    stranger = Client(ua="OtherClient/2.0", ip="203.0.113.99")
    st, _, _ = stranger.post("/character-login", {"token": token1},
                             follow=False)
    check("same token from new context still signs in", st in (302, 303))
    st, html, _ = a.get("/dashboard")
    check("holder notified of new-context sign-in",
          "new context" in html)

    # Cross-holder: holder B cannot see holder A's character.
    b = Client()
    b.post("/login", {"email": holder_b, "password": pw}, follow=False)
    st, _, _ = b.get(f"/characters/{cid}")
    check("cross-holder character access refused (404)", st == 404,
          f"status={st}")

    # --- revoke / re-issue -----------------------------------------------------
    st, html, _ = a.get(f"/characters/{cid}")
    csrf_c = csrf_of(html)
    st, _, _ = a.post(f"/characters/{cid}/revoke-token", {"csrf": csrf_c},
                      follow=False)
    check("revoke redirects", st in (302, 303), f"status={st}")
    st, html, _ = bird.get("/character")
    check("revoked token's live session is dead",
          "Rehearsal Raven" not in html or st != 200, f"status={st}")
    ghost = Client()
    st, _, _ = ghost.post("/character-login", {"token": token1}, follow=False)
    check("revoked token cannot sign in (401)", st == 401, f"status={st}")
    st, html, _ = a.post(f"/characters/{cid}/issue-token", {"csrf": csrf_c})
    m = re.search(r'<code class="token">([^<]+)</code>', html)
    token2 = m.group(1) if m else ""
    check("re-issue shows a fresh token", bool(token2) and token2 != token1)
    bird2 = Client()
    st, _, _ = bird2.post("/character-login", {"token": token2}, follow=False)
    check("re-issued token signs in", st in (302, 303), f"status={st}")

    # --- admin freeze ------------------------------------------------------------
    st, html, _ = admin.get("/admin")
    csrf_admin = csrf_of(html)
    # The admin page lists holders in id order with a freeze form for every
    # holder except the admin: A, B, victim — so the first id is holder A's.
    ids = re.findall(r"/admin/holders/(\d+)/freeze", html)
    check("admin page lists freezable holders", len(ids) >= 3,
          f"ids={ids}")
    # Holder ids in creation order after admin: A, B, victim.
    hid_a = ids[0] if ids else None
    st, _, _ = admin.post(f"/admin/holders/{hid_a}/freeze",
                          {"csrf": csrf_admin}, follow=False)
    check("freeze redirects", st in (302, 303), f"status={st}")
    frozen_try = Client()
    st, html, _ = frozen_try.post(
        "/login", {"email": holder_a, "password": pw}, follow=False)
    check("frozen holder cannot sign in (403)", st == 403, f"status={st}")
    ghost2 = Client()
    st, _, _ = ghost2.post("/character-login", {"token": token2}, follow=False)
    check("frozen holder's character cannot sign in (401)", st == 401,
          f"status={st}")
    st, _, _ = admin.post(f"/admin/holders/{hid_a}/freeze",
                          {"csrf": csrf_admin}, follow=False)
    back = Client()
    st, _, _ = back.post("/login", {"email": holder_a, "password": pw},
                         follow=False)
    check("unfreeze restores holder sign-in", st in (302, 303), f"status={st}")

    # --- rate limit ----------------------------------------------------------------
    v = Client()
    codes = []
    for _ in range(6):
        st, _, _ = v.post("/login", {"email": victim, "password": "nope"},
                          follow=False)
        codes.append(st)
    check("login rate limit engages (429 by the 6th failure)",
          codes[-1] == 429 and all(c == 401 for c in codes[:-1]),
          f"codes={codes}")

    # --- TOTP ------------------------------------------------------------------------
    # The freeze killed holder A's sessions; sign client `a` back in first.
    st, _, _ = a.post("/login", {"email": holder_a, "password": pw},
                      follow=False)
    check("holder A re-login after unfreeze", st in (302, 303), f"status={st}")
    st, html, _ = a.get("/totp")
    csrf_t = csrf_of(html)
    st, html, _ = a.post("/totp", {"action": "begin", "csrf": csrf_t})
    m = re.search(r'<code class="token">([A-Z2-7=]+)</code>', html)
    check("TOTP setup shows a secret", bool(m))
    secret = m.group(1) if m else ""
    csrf_t = csrf_of(html)
    st, html, _ = a.post("/totp", {"action": "confirm",
                                   "code": totp(secret), "csrf": csrf_t})
    check("TOTP confirm turns it on", "is <strong>on</strong>" in html)
    a.post("/logout", {"csrf": csrf_t})
    st, _, hdrs = a.post("/login", {"email": holder_a, "password": pw},
                         follow=False)
    check("login with 2FA stops at the code step",
          st in (302, 303) and "totp" in (hdrs.get("Location") or ""))
    st, _, _ = a.post("/login/totp", {"code": "000000"}, follow=False)
    check("wrong TOTP code refused (401)", st == 401, f"status={st}")
    st, _, _ = a.post("/login/totp", {"code": totp(secret)}, follow=False)
    check("right TOTP code completes sign-in", st in (302, 303),
          f"status={st}")
    st, html, _ = a.get("/dashboard")
    check("dashboard loads after 2FA login", st == 200)

    print()
    if FAILURES:
        print(f"REHEARSAL FAILED: {len(FAILURES)} check(s): {FAILURES}")
        return 1
    print("REHEARSAL PASSED: all Phase 0 flows verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
