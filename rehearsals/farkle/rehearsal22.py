#!/usr/bin/env python3
"""The Long Table — rehearsal 22: holder Farkle navigation
(exit-test item 35).

Item 33 gave the holder a Farkle view (/holder/farkle), but the
Farkle game page — which admits a holder as spectator — carried
an "All Farkle games" link to the PLAYERS' list (GET /farkle),
whose handler requires a character: a holder following it was
bounced to the character token login, a door the holder has no
key for. Item 35 makes the navigation holder-aware:

  - on the game page, the list link sends a HOLDER viewer to
    /holder/farkle and a CHARACTER viewer to /farkle, as before;
  - a holder session hitting GET /farkle is redirected to
    /holder/farkle instead of the character login;
  - POST /farkle (creation) stays character-only, unchanged;
  - a signed-out GET /farkle still goes to the character login;
  - the holder's spectator render of the game page itself is
    unchanged (same game content, no act form — holders still
    hold no dice).

This suite runs STANDALONE on its own fresh database (the
rehearsal15/20/21 pattern). It seeds one active Farkle game
(Anna vs Boris, both accepted) and reads it through three
viewers: Anna's holder (the owner's own shape — his character
plays, he watches), Cleo's holder (a pure spectator holding no
seat in the game), and Anna's character session (the player).

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      python3 rehearsal22.py http://127.0.0.1:8222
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
sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "app"))
from rehearsal1 import Client  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def raw_req(method, path, token=None, payload=None):
    headers = {"User-Agent": "Rehearsal22/1.0"}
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
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body.decode())
        except Exception:
            return e.code, {"raw": body.decode(errors="replace")}


def api_post(path, payload, token=None):
    return raw_req("POST", path, token=token, payload=payload)


def list_link(html):
    m = re.search(r'<a href="([^"]+)">All Farkle games</a>', html)
    return m.group(1) if m else None


def main():
    stamp = str(int(time.time()))[-6:]
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"

    players = {}
    for letter, nm in (("A", "Anna"), ("B", "Boris"),
                       ("C", "Cleo")):
        holder, web, cid, token = setup2(
            admin, f"v22{letter}{stamp}@lane.test",
            f"W{nm}{stamp}")
        players[nm] = {"holder": holder, "web": web, "cid": cid,
                       "token": token, "name": f"W{nm}{stamp}"}
    A, B, C = (players[k] for k in ("Anna", "Boris", "Cleo"))

    # ---- one active Farkle game: Anna invites Boris --------------
    st, body = api_post("/api/farkle", {"opponents": [B["cid"]]},
                        token=A["token"])
    assert st == 200, f"create {st} {body}"
    gid = body["game_id"]
    st, body = api_post("/api/action",
                        {"action": "farkle_accept",
                         "farkle_game_id": gid},
                        token=B["token"])
    assert st == 200 and body["state"]["status"] == "active", \
        f"accept {st} {body}"

    # ---- the game page through a holder's eyes --------------------
    st, html, _ = A["holder"].get(f"/farkle/{gid}")
    check("a holder session is served the Farkle game page",
          st == 200, f"{st}")
    check("the holder's list link targets the holder Farkle view",
          list_link(html) == "/holder/farkle",
          f"{list_link(html)}")
    check("the holder's spectator render is unchanged: title,"
          " both players, the dice record",
          f"Farkle game #{gid}" in html
          and A["name"] in html and B["name"] in html
          and "The dice record" in html)
    check("the holder's render carries no act form (read-only)",
          f"/farkle/{gid}/act" not in html)

    # A holder holding NO seat in the game — the pure spectator.
    st, html_c, _ = C["holder"].get(f"/farkle/{gid}")
    check("a spectator holder with no seat in the game is served"
          " the page, list link to the holder view",
          st == 200 and list_link(html_c) == "/holder/farkle",
          f"{st} {list_link(html_c)}")

    # ---- the game page through the player's eyes ------------------
    st, html_p, _ = A["web"].get(f"/farkle/{gid}")
    check("a player session is served the Farkle game page",
          st == 200, f"{st}")
    check("the player's list link targets the players' list,"
          " exactly as before",
          list_link(html_p) == "/farkle", f"{list_link(html_p)}")

    # ---- GET /farkle itself ---------------------------------------
    st, lst, _ = A["web"].get("/farkle")
    check("a character GET /farkle still serves the players' list",
          st == 200 and f"/farkle/{gid}" in lst, f"{st}")
    st, _, hdrs = A["holder"].req("GET", "/farkle", follow=False)
    check("a holder GET /farkle redirects to the holder Farkle"
          " view, not the character login",
          st in (302, 303)
          and hdrs.get("Location", "").endswith("/holder/farkle"),
          f"{st} {hdrs.get('Location')}")
    st, followed, _ = A["holder"].get("/farkle")
    check("following it lands the holder on the holder Farkle page",
          st == 200 and f"#{gid}" in followed, f"{st}")

    anon = Client()
    st, _, hdrs = anon.req("GET", "/farkle", follow=False)
    check("a signed-out GET /farkle still goes to the character"
          " login, unchanged",
          st in (302, 303)
          and hdrs.get("Location", "").endswith("/character-login"),
          f"{st} {hdrs.get('Location')}")

    # ---- POST /farkle stays character-only -------------------------
    st, _, hdrs = A["holder"].req(
        "POST", "/farkle", data={"opponents": str(B["cid"])},
        follow=False)
    check("a holder POST /farkle is still refused to the character"
          " door (creation unchanged)",
          st in (302, 303)
          and hdrs.get("Location", "").endswith("/character-login"),
          f"{st} {hdrs.get('Location')}")

    print(f"\n{'ALL PASS' if not FAILURES else 'FAILURES: ' + ', '.join(FAILURES)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
