#!/usr/bin/env python3
"""The Long Table — parity-fix rehearsal (2026-11-26): the piece-set
lean twin. Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py … rehearsal12.py against the same instance (the
suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal13.py http://127.0.0.1:8140

Covers the one gap the parity audit found — the character's
piece-set choice (POST /character/piece-set) had no lean twin:

- auth: a bogus token is refused 401 on BOTH new routes, in the
  lean door's JSON error dialect.
- GET /api/piece-set lists the registered sets (id + display name,
  the registry's own pairs) and the caller's current pick — the
  classic default when nothing is saved, exactly as the web
  character home shows it.
- POST /api/piece-set with a valid set answers 200 and the pick
  persists: a later lean GET reports it AND the web character
  home shows the same pick selected (one stored pick, shared by
  both doors — the write is save_piece_set itself).
- POST with a bogus set is refused 400 with the web flow's own
  message ("That is not a piece set.") and the pick is unchanged;
  a missing set_id is refused the same way.
- the web door still works and writes the SAME stored pick: a
  web POST /character/piece-set change is what the lean GET
  reports next.
- a second character's pick is independent: her default, and then
  her own lean choice, neither move nor are moved by the first
  character's picks.
- GET /api/help advertises both new routes.
- the lean budget: the porch is untouched by the fix — a quiet
  porch's byte size is identical before and after a piece-set
  POST, and no piece-set key rides the porch payload (the routes
  are pull-on-demand).
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers, house pattern)
from rehearsal1 import Client, csrf_of, csrf_for  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []

# The registry's own pairs (app.py PIECE_SETS), in the sorted
# order both doors present them.
EXPECTED_SETS = [
    {"id": "classic", "name": "Classic"},
    {"id": "military", "name": "Military (placeholder marks)"},
]


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def raw_req(method, path, token=None, payload=None):
    """One lean-door call; returns (status, parsed, raw_byte_len)."""
    headers = {"User-Agent": "Rehearsal13/1.0"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-Character-Token"] = token
    req = urllib.request.Request(BASE + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return r.status, json.loads(body.decode()), len(body)
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body.decode()), len(body)
        except Exception:
            return e.code, {"raw": body.decode()}, len(body)


def api_get(path, token):
    st, body, _ = raw_req("GET", path, token=token)
    return st, body


def api_post(path, payload, token=None):
    st, body, _ = raw_req("POST", path, token=token, payload=payload)
    return st, body


def porch(token):
    st, body, n = raw_req("POST", "/api/porch",
                          payload={"token": token})
    assert st == 200, f"porch {st} {body}"
    return body, n


def web_pick(char):
    """The piece set the web character home shows as selected —
    the home's only <select> is the piece-set form."""
    st, html, _ = char.get("/character")
    assert st == 200, f"character home {st}"
    m = re.search(r'<option value="([^"]+)" selected>', html)
    return m.group(1) if m else None


def has_key(obj, key):
    if isinstance(obj, dict):
        return key in obj or any(has_key(v, key)
                                 for v in obj.values())
    if isinstance(obj, list):
        return any(has_key(v, key) for v in obj)
    return False


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def main():
    stamp = str(int(time.time()))[-6:]
    name_a = f"Parity Ana {stamp}"
    name_b = f"Parity Bea {stamp}"
    admin = admin_client()
    check("admin login", True)
    _, ana, a_id, tok_a = setup2(
        admin, f"parity-a-{stamp}@example.com", name_a)
    _, bea, b_id, tok_b = setup2(
        admin, f"parity-b-{stamp}@example.com", name_b)
    check("two approved characters set up", True)

    # ------------------------------------------------- auth gates --
    st, body = api_get("/api/piece-set", "lt_bogus")
    check("GET /api/piece-set refuses a bogus token (401)",
          st == 401 and body.get("error") == "invalid token",
          f"{st} {body}")
    st, body = api_post("/api/piece-set",
                        {"token": "lt_bogus", "set_id": "military"})
    check("POST /api/piece-set refuses a bogus token (401)",
          st == 401 and body.get("error") == "invalid token",
          f"{st} {body}")

    # ------------------------------------------------------ the GET --
    st, body = api_get("/api/piece-set", tok_a)
    check("GET /api/piece-set answers an approved character",
          st == 200 and body.get("character") == name_a,
          f"{st} {body}")
    check("GET lists the registered sets (id + display name)",
          body.get("piece_sets") == EXPECTED_SETS,
          f"{body.get('piece_sets')}")
    check("GET's current pick is the classic default (nothing saved)",
          body.get("piece_set") == "classic", f"{body.get('piece_set')}")
    check("the web home shows the same default pick",
          web_pick(ana) == "classic")

    # ------------------------------------------- the lean budget ----
    _, quiet_before = porch(tok_a)
    check("a quiet porch is small in bytes (the lean budget)",
          quiet_before < 1024, f"{quiet_before} bytes")

    # ----------------------------------------------------- the POST --
    st, body = api_post("/api/piece-set",
                        {"token": tok_a, "set_id": "military"})
    check("POST a valid set lands (200, ok, the new pick returned)",
          st == 200 and body.get("ok") is True
          and body.get("piece_set") == "military", f"{st} {body}")
    st, body = api_get("/api/piece-set", tok_a)
    check("the pick persists — a later lean GET reports it",
          st == 200 and body.get("piece_set") == "military",
          f"{body.get('piece_set')}")
    check("the web character home shows the same pick (shared write)",
          web_pick(ana) == "military")
    body_p, quiet_after = porch(tok_a)
    check("the porch is untouched by the piece-set POST (same bytes)",
          quiet_after == quiet_before,
          f"{quiet_before} -> {quiet_after}")
    check("no piece-set key rides the porch payload",
          not has_key(body_p, "piece_set")
          and not has_key(body_p, "piece_sets"))

    # ------------------------------------------- refused picks -------
    st, body = api_post("/api/piece-set",
                        {"token": tok_a, "set_id": "bogus"})
    check("POST a bogus set is refused 400, the web flow's message",
          st == 400
          and body.get("error") == "That is not a piece set.",
          f"{st} {body}")
    st, body = api_post("/api/piece-set", {"token": tok_a})
    check("POST with no set_id is refused the same way (400)",
          st == 400
          and body.get("error") == "That is not a piece set.",
          f"{st} {body}")
    st, body = api_get("/api/piece-set", tok_a)
    check("the pick is unchanged after the refused posts",
          body.get("piece_set") == "military",
          f"{body.get('piece_set')}")

    # ------------------------------------------- the web door --------
    st, _, _ = ana.post("/character/piece-set", {
        "set_id": "classic", "csrf": csrf_for(ana, "/character")},
        follow=False)
    check("the web door still takes the pick (302)",
          st in (302, 303), f"status={st}")
    st, body = api_get("/api/piece-set", tok_a)
    check("the lean GET reports the web door's write (same store)",
          body.get("piece_set") == "classic",
          f"{body.get('piece_set')}")

    # ------------------------------------------- independence --------
    st, body = api_get("/api/piece-set", tok_b)
    check("the second character still holds her own (default) pick",
          body.get("piece_set") == "classic",
          f"{body.get('piece_set')}")
    st, body = api_post("/api/piece-set",
                        {"token": tok_b, "set_id": "military"})
    check("the second character makes her own lean pick",
          st == 200 and body.get("piece_set") == "military",
          f"{st} {body}")
    st, body = api_get("/api/piece-set", tok_a)
    check("the first character's pick is unmoved by the second's",
          body.get("piece_set") == "classic",
          f"{body.get('piece_set')}")
    check("the second character's web home shows her own pick",
          web_pick(bea) == "military")

    # -------------------------------------------------- item 23 ------
    st, body = api_get("/api/help", tok_a)
    routes = {(r["method"], r["path"])
              for r in body.get("routes", [])}
    check("GET /api/help advertises GET /api/piece-set",
          ("GET", "/api/piece-set") in routes)
    check("GET /api/help advertises POST /api/piece-set",
          ("POST", "/api/piece-set") in routes)

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
