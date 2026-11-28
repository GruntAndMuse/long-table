#!/usr/bin/env python3
"""The Long Table — Farkle module switch rehearsal (staged).

Two phases, run against two boots of the SAME database (the
runner, run-disabled-local.sh, owns the boots):

  LT_FARKLE_PHASE=setup  — module enabled: create a character
      pair and a pending Farkle game; record {game_id, tokens}
      in the JSON file named by LT_FARKLE_STATE.
  LT_FARKLE_PHASE=check  — module disabled (LT_MODULE_FARKLE=off
      on the server): the game still READS, flagged
      module_enabled=false, exactly as it stood; every write
      door refuses 503; the web page shows the shelved notice.
      Disabling shelves a module's games and touches nothing
      else — that is the property proven here.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
sys.argv = [sys.argv[0], sys.argv[1]]
from rehearsal1 import Client  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]
STATE_PATH = os.environ["LT_FARKLE_STATE"]
PHASE = os.environ["LT_FARKLE_PHASE"]

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def raw_req(method, path, token=None, payload=None):
    headers = {"User-Agent": "Rehearsal17/1.0"}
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


def main():
    if PHASE == "setup":
        stamp = str(int(time.time()))[-6:]
        admin = Client()
        st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                         "password": ADMIN_PW},
                              follow=False)
        assert st in (302, 303), f"admin login {st}"
        _h1, _w1, cid_a, tok_a = setup2(
            admin, f"f17a{stamp}@lane.test", f"FSheldon{stamp}")
        _h2, _w2, cid_b, tok_b = setup2(
            admin, f"f17b{stamp}@lane.test", f"FShelby{stamp}")
        st, body = raw_req("POST", "/api/farkle",
                           token=tok_a,
                           payload={"opponents": [cid_b]})
        assert st == 200, f"create {st} {body}"
        with open(STATE_PATH, "w") as f:
            json.dump({"game_id": body["game_id"],
                       "tok_a": tok_a, "tok_b": tok_b}, f)
        check("setup: a pending Farkle game exists to shelve",
              body["state"]["status"] == "pending")
    else:
        with open(STATE_PATH) as f:
            saved = json.load(f)
        gid, tok_a, tok_b = (saved["game_id"], saved["tok_a"],
                             saved["tok_b"])
        st, body = raw_req("GET", f"/api/farkle/game/{gid}",
                           token=tok_b)
        check("disabled: the shelved game still reads, flagged"
              " disabled, exactly as it stood",
              st == 200 and body["state"]["module_enabled"] is False
              and body["state"]["status"] == "pending",
              f"{st}")
        st, body = raw_req("POST", "/api/action", token=tok_b,
                           payload={"action": "farkle_accept",
                                    "farkle_game_id": gid})
        check("disabled: a play action refuses 503",
              st == 503 and "disabled" in body.get("error", ""),
              f"{st} {body.get('error')}")
        st, body = raw_req("POST", "/api/farkle", token=tok_a,
                           payload={"opponents": []})
        check("disabled: the create door refuses 503",
              st == 503, f"{st}")
        web = Client()
        st, _, _ = web.post("/character-login", {"token": tok_b},
                            follow=False)
        st, html, _ = web.get(f"/farkle/{gid}")
        check("disabled: the web page shows the shelved notice",
              st == 200 and "currently disabled" in html)
        st, porch = raw_req("POST", "/api/porch",
                            payload={"token": tok_b})
        check("disabled: the rest of the Table is untouched"
              " (the porch still answers)", st == 200)
    print(f"\n{'ALL PASS' if not FAILURES else 'FAILURES: ' + ', '.join(FAILURES)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
