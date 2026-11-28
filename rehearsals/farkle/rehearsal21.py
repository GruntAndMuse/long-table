#!/usr/bin/env python3
"""The Long Table — rehearsal 21: the holder's Farkle view
(exit-test item 33).

Farkle shipped with player surfaces only; the holder door had no
Farkle anywhere and the site holder could not see a game, who was
being waited on, or whether one was in progress. Item 33 adds
GET /holder/farkle: every Farkle game, newest first, read-only,
behind the holder login.

This suite runs STANDALONE on its own fresh database (the
rehearsal15/20 pattern), because its assertions want a room
holding exactly the three games it seeds:

  game 1 — PENDING: Anna invites Boris + Cleo; Boris accepts,
           Cleo does not. The holder page must name Cleo as the
           one being waited on.
  game 2 — ACTIVE, mid-turn: Anna vs Boris, banked scores on
           the board and a roll on the table (phase
           await_decision). The page must name the correct
           current player and carry the correct scores.
  game 3 — FINISHED: Cleo vs Dario played to the end. The page
           must name the correct winner and final scores.

Plus the gating discipline: a holder who holds NONE of the
players still sees every game (the wall's every-game scope);
the dashboard links the page; the page carries no form but the
nav's sign-out (read-only); a signed-out request redirects to
the holder login; a character session is redirected to the
holder login and never receives the holder page. Last-activity
stamps are asserted against the action log itself when a
database handle is provided (LT_REHEARSAL_DB for SQLite,
LT_REHEARSAL_PG_URL for Postgres).

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      python3 rehearsal21.py http://127.0.0.1:8221
"""
import json
import os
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
    headers = {"User-Agent": "Rehearsal21/1.0"}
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


def api_get(path, token):
    return raw_req("GET", path, token=token)


def api_post(path, payload, token=None):
    return raw_req("POST", path, token=token, payload=payload)


def act(token, gid, action, **kw):
    payload = {"action": action, "farkle_game_id": gid}
    payload.update(kw)
    return api_post("/api/action", payload, token=token)


def open_db():
    db_path = os.environ.get("LT_REHEARSAL_DB")
    pg_url = os.environ.get("LT_REHEARSAL_PG_URL")
    if db_path:
        import sqlite3
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return lambda sql, p=(): [dict(r) for r in
                                  conn.execute(sql, p)]
    if pg_url:
        import psycopg
        from psycopg.rows import dict_row
        conn = psycopg.connect(pg_url, row_factory=dict_row,
                               autocommit=True)
        return lambda sql, p=(): conn.execute(
            sql.replace("?", "%s"), p).fetchall()
    return None


def state_of(token, gid):
    st, body = api_get(f"/api/farkle/game/{gid}", token)
    assert st == 200, f"state {st} {body}"
    return body["state"]


def play_turn(token, gid, bank_at=300, cap=40):
    """One full turn, adaptively, from the state view's own
    answers (rehearsal18's driver, unchanged discipline)."""
    events = []
    me = state_of(token, gid)
    my_seat = me["you_are_seat"]
    for _ in range(cap):
        st = state_of(token, gid)
        turn = st["turn"]
        if st["status"] != "active" or not turn \
                or turn["seat"] != my_seat:
            return events
        legal = st["legal_actions"]
        if legal == ["roll"]:
            st2, body = act(token, gid, "farkle_roll")
            assert st2 == 200, f"roll {st2} {body}"
            events += [e["type"] for e in body["events"]]
        elif set(legal) == {"keep_roll", "bank"}:
            keep = turn["best_keep"][1]
            if turn["turn_total"] + turn["best_keep"][0] >= bank_at:
                st2, body = act(token, gid, "farkle_bank", keep=keep)
            else:
                st2, body = act(token, gid, "farkle_keep_roll",
                                keep=keep)
            assert st2 == 200, f"{legal} {st2} {body}"
            events += [e["type"] for e in body["events"]]
        else:
            raise AssertionError(f"unexpected legal actions {legal}")
    raise AssertionError("turn did not end within the cap")


def row_of(html, gid):
    """The holder page's table row for one game, or ''."""
    marker = f"#{gid}</td>"
    i = html.find(marker)
    if i < 0:
        return ""
    start = html.rfind("<tr", 0, i)
    end = html.find("</tr>", i)
    return html[start:end] if start >= 0 and end > i else ""


def main():
    stamp = str(int(time.time()))[-6:]
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"

    players = {}
    for letter, nm in (("A", "Anna"), ("B", "Boris"),
                       ("C", "Cleo"), ("D", "Dario")):
        holder, web, cid, token = setup2(
            admin, f"v21{letter}{stamp}@lane.test",
            f"V{nm}{stamp}")
        players[nm] = {"holder": holder, "web": web, "cid": cid,
                       "token": token, "name": f"V{nm}{stamp}"}
    A, B, C, D = (players[k] for k in ("Anna", "Boris",
                                       "Cleo", "Dario"))
    by_cid = {p["cid"]: p for p in players.values()}

    # ---- game 1: pending, waiting on Cleo -----------------------
    st, body = api_post("/api/farkle",
                        {"opponents": [B["cid"], C["cid"]]},
                        token=A["token"])
    assert st == 200, f"create g1 {st} {body}"
    gid1 = body["game_id"]
    st, body = act(B["token"], gid1, "farkle_accept")
    assert st == 200 and body["state"]["status"] == "pending"
    v1 = state_of(A["token"], gid1)
    assert v1["status"] == "pending"

    # ---- game 2: active, mid-turn, scores on the board ----------
    st, body = api_post("/api/farkle", {"opponents": [B["cid"]]},
                        token=A["token"])
    assert st == 200, f"create g2 {st} {body}"
    gid2 = body["game_id"]
    st, body = act(B["token"], gid2, "farkle_accept")
    assert st == 200 and body["state"]["status"] == "active"
    fixture = None
    for _ in range(30):
        v = state_of(A["token"], gid2)
        if v["status"] != "active":
            break
        scored = any(p["score"] > 0 for p in v["players"])
        if scored and v["turn"] \
                and v["turn"]["phase"] == "await_decision":
            fixture = v
            break
        cur = by_cid[v["turn"]["player"]]
        if scored and v["turn"]["phase"] == "await_roll":
            st, _ = act(cur["token"], gid2, "farkle_roll")
            assert st == 200, f"fixture roll {st}"
        else:
            play_turn(cur["token"], gid2)
    check("the active fixture reaches mid-turn with banked scores",
          fixture is not None)
    if fixture is None:
        print("FAILURES: fixture")
        return 1
    turn_name = by_cid[fixture["turn"]["player"]]["name"]
    scores2 = " · ".join(str(p["score"]) for p in fixture["players"])

    # ---- game 3: played to the finish ---------------------------
    st, body = api_post("/api/farkle", {"opponents": [D["cid"]]},
                        token=C["token"])
    assert st == 200, f"create g3 {st} {body}"
    gid3 = body["game_id"]
    act(D["token"], gid3, "farkle_accept")
    finished = None
    turns = 0
    while turns < 400:
        v = state_of(C["token"], gid3)
        if v["status"] == "finished":
            finished = v
            break
        who = C if v["turn"]["seat"] == 0 else D
        play_turn(who["token"], gid3)
        turns += 1
    check("the finished fixture finishes within 400 turns",
          finished is not None, f"turns={turns}")
    if finished is None:
        print("FAILURES: fixture")
        return 1
    winner_names = [p["name"] for p in finished["players"]
                    if p["id"] in finished["winners"]]
    scores3 = " · ".join(str(p["score"]) for p in finished["players"])

    # ---- the holder view -----------------------------------------
    # Anna's holder holds ONLY Anna; games 1-3 involve three other
    # holders' characters. The page must still list every game.
    holder = A["holder"]
    st, html, _ = holder.get("/holder/farkle")
    check("the holder Farkle page answers 200 for a holder",
          st == 200, f"{st}")
    st, dash, _ = holder.get("/dashboard")
    check("the dashboard links the holder Farkle page",
          st == 200 and 'href="/holder/farkle"' in dash)
    rows = {g: row_of(html, g) for g in (gid1, gid2, gid3)}
    check("the page lists every Farkle game",
          all(rows.values()),
          f"{[bool(r) for r in rows.values()]}")
    pos = {g: html.find(f"#{g}</td>") for g in (gid1, gid2, gid3)}
    check("the games list newest first",
          0 <= pos[gid3] < pos[gid2] < pos[gid1],
          f"{pos}")
    r1 = rows[gid1]
    check("the pending game reads pending, waiting on the"
          " unaccepted player by name",
          "pending" in r1 and f"waiting on {C['name']}" in r1)
    check("the pending row shows each player's acceptance state",
          f"{C['name']} (waiting)" in r1
          and f"{B['name']} (accepted)" in r1
          and f"{A['name']} (accepted)" in r1)
    r2 = rows[gid2]
    check("the active game names the correct player to play",
          "active" in r2 and f"{turn_name} to play" in r2)
    check("the active game carries the correct scores",
          scores2 in r2, f"want '{scores2}'")
    r3 = rows[gid3]
    check("the finished game names the correct winner",
          "finished" in r3
          and f"won by {', '.join(winner_names)}" in r3,
          f"want {winner_names}")
    check("the finished game carries the correct final scores",
          scores3 in r3, f"want '{scores3}'")
    check("the page is read-only (no form but the nav sign-out)",
          html.count("<form") == 1, f"{html.count('<form')}")
    check("no module-disabled note while the module is enabled",
          "currently disabled" not in html)

    # A second holder (Cleo's, holding none of game 2's players
    # and only one of game 3's) sees the same every-game list.
    st, html2, _ = C["holder"].get("/holder/farkle")
    check("a holder with no seat in a game still sees it listed",
          st == 200 and bool(row_of(html2, gid2)))

    # ---- last activity, against the action log itself ------------
    dbq = open_db()
    if dbq:
        for gid, row in ((gid1, r1), (gid3, r3)):
            last = dbq("SELECT MAX(at) AS at FROM farkle_actions"
                       " WHERE game_id=?", (gid,))[0]["at"]
            check(f"game {gid}'s row carries its true last-activity"
                  " stamp", bool(last) and last in row,
                  f"want {last}")
    else:
        print("NOTE no database handle: last-activity assertions"
              " skipped (set LT_REHEARSAL_DB or LT_REHEARSAL_PG_URL)")

    # ---- gating ---------------------------------------------------
    anon = Client()
    st, _, hdrs = anon.req("GET", "/holder/farkle", follow=False)
    check("a signed-out request redirects to the holder login",
          st in (302, 303)
          and hdrs.get("Location", "").endswith("/login"),
          f"{st} {hdrs.get('Location')}")
    st, _, hdrs = A["web"].req("GET", "/holder/farkle", follow=False)
    check("a character session is redirected to the holder login,"
          " never served the holder page",
          st in (302, 303)
          and hdrs.get("Location", "").endswith("/login"),
          f"{st} {hdrs.get('Location')}")
    st, followed, _ = A["web"].get("/holder/farkle")
    check("following the redirect lands a character on the login"
          " page, not the holder Farkle page",
          f"#{gid1}</td>" not in followed
          and "waiting on" not in followed)

    print(f"\n{'ALL PASS' if not FAILURES else 'FAILURES: ' + ', '.join(FAILURES)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
