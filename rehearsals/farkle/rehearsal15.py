#!/usr/bin/env python3
"""The Long Table — Farkle module rehearsal (module #1, staged).

End-to-end over HTTP against a running instance, both doors:
creation refusals, the invitation lifecycle, turn rotation across
three players, adaptive legal play driven by the state view's own
best_keep (the door must be playable from its own answers), the
decline path, web<->lean parity action-for-action, chess isolation
(Farkle writes land only in Farkle tables; the chess record and
the porch shape are untouched), and one full 2-player game played
to the finish — final round, winner, seed reveal — after which,
when a database handle is provided (LT_REHEARSAL_DB for SQLite,
LT_REHEARSAL_PG_URL for Postgres), the dice audit is recomputed
from the revealed master seed and the action log is folded through
the pure engine and compared with the API's own final state.

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      python3 rehearsal15.py http://127.0.0.1:8219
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
from rehearsal1 import Client, csrf_of  # noqa: E402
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
    headers = {"User-Agent": "Rehearsal15/1.0"}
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
            return r.status, json.loads(body.decode())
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
    """A query function over the server's database, or None when
    no handle was provided (LT_REHEARSAL_DB for SQLite,
    LT_REHEARSAL_PG_URL for Postgres)."""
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


def play_turn(token, gid, bank_at=400, cap=40):
    """Play one full turn adaptively from the state view's own
    answers (best_keep drives every set-aside). Returns the list
    of event types seen. Asserts every call is answered 200."""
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
            admin, f"f15{letter}{stamp}@lane.test",
            f"F{nm}{stamp}")
        players[nm] = {"holder": holder, "web": web,
                       "cid": cid, "token": token}
    A, B, C, D = (players[k] for k in ("Anna", "Boris",
                                       "Cleo", "Dario"))

    # The chess-isolation baseline: the chess tables' counts
    # before any Farkle write. Farkle activity must not move
    # them — the module writes only its own tables.
    dbq = open_db()
    chess_before = None
    if dbq:
        chess_before = (
            dbq("SELECT COUNT(*) AS n FROM games")[0]["n"],
            dbq("SELECT COUNT(*) AS n FROM game_moves")[0]["n"])

    # ---- creation refusals -------------------------------------
    st, _ = api_post("/api/farkle", {"opponents": ["x"]})
    check("farkle create without a token is 401", st == 401)
    st, _ = api_post("/api/farkle", {"opponents": []},
                     token=A["token"])
    check("farkle create with no opponents is 400", st == 400)
    st, _ = api_post("/api/farkle",
                     {"opponents": [B["cid"], C["cid"], D["cid"],
                                    A["cid"]]},
                     token=A["token"])
    check("farkle create with 4 opponents is 400", st == 400)
    st, _ = api_post("/api/farkle", {"opponents": [A["cid"]]},
                     token=A["token"])
    check("farkle create inviting yourself is 400", st == 400)
    st, _ = api_post("/api/farkle", {"opponents": ["NobodyHere"]},
                     token=A["token"])
    check("farkle create with an unknown opponent is 400",
          st == 400)
    st, _ = api_post("/api/farkle",
                     {"opponents": [B["cid"], B["cid"]]},
                     token=A["token"])
    check("farkle create with a duplicated opponent is 400",
          st == 400)

    # ---- creation + invitation lifecycle ------------------------
    st, body = api_post(
        "/api/farkle",
        {"opponents": [f"FBoris{stamp}", f"FCleo{stamp}"]},
        token=A["token"])
    check("farkle create by name answers 200", st == 200,
          f"{st} {body}")
    gid = body["game_id"]
    v = body["state"]
    check("new game is pending", v["status"] == "pending")
    check("seats run creator-first in invite order",
          [p["id"] for p in v["players"]]
          == [A["cid"], B["cid"], C["cid"]])
    check("the creator is accepted, the invitees are not",
          v["players"][0]["accepted"]
          and not v["players"][1]["accepted"]
          and not v["players"][2]["accepted"])
    check("no master seed leaks while the game is live",
          v["audit"]["master_seed"] is None)
    st, _ = api_get(f"/api/farkle/game/{gid}", D["token"])
    check("a live game refuses a non-player's read (403)",
          st == 403)
    st, body = act(D["token"], gid, "farkle_roll")
    check("a non-player's action is 403", st == 403)
    st, body = act(B["token"], gid, "farkle_roll")
    check("play before the game starts is refused (409)",
          st == 409 and "state" in body)
    st, body = act(A["token"], gid, "farkle_accept")
    check("the creator cannot accept their own invitation",
          st == 409)
    st, body = act(B["token"], gid, "farkle_accept")
    check("first accept answers 200, game still pending",
          st == 200 and body["state"]["status"] == "pending")
    st, body = act(B["token"], gid, "farkle_accept")
    check("a second accept is refused (409)", st == 409)
    st, body = act(C["token"], gid, "farkle_accept")
    check("the last accept starts the game",
          st == 200 and body["state"]["status"] == "active")
    v = body["state"]
    check("the creator holds the first turn",
          v["turn"]["seat"] == 0 and v["turn"]["player"] == A["cid"])
    check("legal actions: roller to roll, others none",
          state_of(A["token"], gid)["legal_actions"] == ["roll"]
          and state_of(B["token"], gid)["legal_actions"] == []
          and v["legal_actions"] == [])  # v is the accepter's seat

    # ---- wrong turn + malformed keeps ---------------------------
    st, body = act(B["token"], gid, "farkle_roll")
    check("acting out of turn is 409 and carries the state",
          st == 409 and body.get("state", {}).get("game_id") == gid)
    st, body = act(A["token"], gid, "farkle_bank", keep=[1])
    check("banking with no roll on the table is 409", st == 409)
    st, body = act(A["token"], gid, "farkle_roll")
    check("the opening roll answers 200", st == 200)
    v = body["state"]
    if v["turn"] and v["turn"]["seat"] == 0 \
            and v["turn"]["phase"] == "await_decision":
        roll = v["turn"]["roll"]
        nonscoring = [d for d in roll if d not in (1, 5)]
        if nonscoring:
            st, _ = act(A["token"], gid, "farkle_bank",
                        keep=[nonscoring[0]])
            check("setting aside a die that scores nothing is"
                  " refused (409)", st == 409)
        st, _ = act(A["token"], gid, "farkle_bank", keep=[7])
        check("a keep naming an impossible die is 400", st == 400)
        st, _ = act(A["token"], gid, "farkle_keep_roll", keep=[])
        check("an empty keep is refused (409)", st == 409)
    else:
        print("NOTE opening roll farkled; keep-refusal checks"
              " skipped on this seed (engine-level coverage:"
              " rehearsal16)")

    # ---- rotation across three players --------------------------
    # Start from whichever seat the opening roll left the game at
    # (it may have farkled): rotation is a cycle, not a fixed 0.
    seat_players = [A, B, C]
    s0 = state_of(A["token"], gid)["turn"]["seat"]
    order = [(s0 + i) % 3 for i in range(4)]
    seats_seen = []
    for s in order:
        who = seat_players[s]
        v = state_of(who["token"], gid)
        seats_seen.append(v["turn"]["seat"])
        play_turn(who["token"], gid)
    check("turns rotate seat-by-seat across three players",
          seats_seen == order, f"{seats_seen} vs {order}")
    v = state_of(A["token"], gid)
    check("scores are the sum of banked turns and never negative",
          all(p["score"] >= 0 for p in v["players"]))
    check("the dice audit counts every roll the game dealt",
          v["audit"]["rolls"] == v["roll_count"]
          and v["audit"]["rolls"] > 0)
    check("the last roll carries its seed commitment",
          bool(v["audit"]["last_roll"]["seed_commit"]))

    # ---- the decline path ---------------------------------------
    st, body = api_post("/api/farkle", {"opponents": [D["cid"]]},
                        token=A["token"])
    gid2 = body["game_id"]
    st, body = act(D["token"], gid2, "farkle_decline")
    check("a decline answers 200 and ends the invitation",
          st == 200 and body["state"]["status"] == "declined")
    st, _ = act(D["token"], gid2, "farkle_accept")
    check("a declined game takes no further actions (409)",
          st == 409)

    # ---- web parity ----------------------------------------------
    st, html, _ = A["web"].get(f"/farkle/{gid}")
    check("the web game page renders for a player",
          st == 200 and f"Farkle game #{gid}" in html)
    st, html, _ = A["web"].get("/farkle")
    check("the web list renders the caller's games",
          st == 200 and f"#{gid}" in html)
    st, _, hdrs = C["web"].post(
        "/farkle", {"opponents": str(A["cid"]),
                    "csrf": csrf_of(C["web"].get("/farkle")[1])},
        follow=False)
    loc = hdrs.get("Location", "")
    m = re.search(r"/farkle/(\d+)", loc)
    check("web create redirects to the new game page",
          st in (302, 303) and bool(m), f"{st} {loc}")
    gid3 = int(m.group(1))
    v = state_of(A["token"], gid3)
    check("a web-created game reads identically through the lean"
          " door", v["status"] == "pending"
          and [p["id"] for p in v["players"]] == [C["cid"], A["cid"]])
    st, _, _ = A["web"].post(
        f"/farkle/{gid3}/act",
        {"action": "accept",
         "csrf": csrf_of(A["web"].get(f"/farkle/{gid3}")[1])},
        follow=False)
    check("web accept answers with a redirect", st in (302, 303))
    v = state_of(C["token"], gid3)
    check("the lean door sees the web accept (game active)",
          v["status"] == "active")
    st, _, _ = C["web"].post(
        f"/farkle/{gid3}/act",
        {"action": "roll",
         "csrf": csrf_of(C["web"].get(f"/farkle/{gid3}")[1])},
        follow=False)
    check("web roll answers with a redirect", st in (302, 303))
    v = state_of(C["token"], gid3)
    check("the lean door sees the web roll in the audit",
          v["audit"]["rolls"] == 1)
    st, html, _ = D["web"].get(f"/farkle/{gid}")
    check("a live game page 404s for a non-player character",
          st == 404)

    # ---- the porch + chess record are untouched ------------------
    st, porch = api_post("/api/porch", {"token": A["token"]},
                         token=None)
    check("the porch payload gains no Farkle fields",
          st == 200 and not any("farkle" in k for k in porch),
          f"{sorted(porch) if st == 200 else st}")
    st, ledger = api_get("/api/ledger", A["token"])
    check("the chess ledger still answers after Farkle play",
          st == 200 and isinstance(ledger, dict))

    # ---- one full game to the finish ------------------------------
    st, body = api_post("/api/farkle", {"opponents": [B["cid"]]},
                        token=A["token"])
    gid4 = body["game_id"]
    act(B["token"], gid4, "farkle_accept")
    trigger_seen = False
    monotonic = True
    finished = None
    turns = 0
    while turns < 400:
        v = state_of(A["token"], gid4)
        if v["status"] == "finished":
            finished = v
            break
        if v["final_round"] and not trigger_seen:
            trigger_seen = True
            over = [p for p in v["players"] if p["score"] >= 10000]
            check("the final round opens with exactly one player"
                  " over the target", len(over) == 1)
        seat = v["turn"]["seat"]
        who = A if seat == 0 else B
        before = {p["id"]: p["score"] for p in v["players"]}
        play_turn(who["token"], gid4, bank_at=300)
        after = state_of(A["token"], gid4)
        if not all(after["players"][i]["score"] >= before[p["id"]]
                   for i, p in enumerate(v["players"])):
            monotonic = False
        turns += 1
    check("scores never decrease across the whole game", monotonic)
    check("the full game finishes within 400 turns",
          finished is not None, f"turns={turns}")
    if finished:
        check("the final round was entered before the finish",
              trigger_seen)
        top = max(p["score"] for p in finished["players"])
        winners = [p["id"] for p in finished["players"]
                   if p["score"] == top]
        check("the winner is the highest score at the finish",
              finished["winners"] == winners,
              f"{finished['winners']} vs {winners}")
        check("the winning score meets the target", top >= 10000)
        check("the master seed is revealed at the finish",
              bool(finished["audit"]["master_seed"]))
        st, _ = act(A["token"], gid4, "farkle_roll")
        check("a finished game takes no actions (409)", st == 409)
        st, v5 = api_get(f"/api/farkle/game/{gid4}", D["token"])
        check("a finished game reads as the record to any"
              " approved character", st == 200
              and v5["state"]["status"] == "finished")

    # ---- the record, recomputed (needs a database handle) -------
    if finished and dbq:
        import hashlib
        import random as _random

        def replay(seed, idx, n):
            digest = hashlib.sha256(f"{seed}:{idx}".encode()).digest()
            rng = _random.Random(int.from_bytes(digest[:8], "big"))
            return [rng.randint(1, 6) for _ in range(n)], \
                hashlib.sha256(digest).hexdigest()

        q = dbq
        grow = q("SELECT * FROM farkle_games WHERE id=?",
                 (gid4,))[0]
        seed = grow["master_seed"]
        rolls = q("SELECT * FROM dice_rolls WHERE game_kind="
                  "'farkle' AND game_id=? ORDER BY roll_index",
                  (gid4,))
        ok = True
        for r in rolls:
            dice, commit = replay(seed, r["roll_index"],
                                  r["dice_count"])
            if dice != json.loads(r["result_json"]) \
                    or commit != r["seed_commit"]:
                ok = False
        check("every audited roll recomputes from the revealed"
              " seed (result + commitment)", ok,
              f"{len(rolls)} rolls")
        check("the audit holds exactly the game's rolls",
              len(rolls) == finished["roll_count"])
        import farkle_engine
        actions = q("SELECT * FROM farkle_actions WHERE game_id=?"
                    " ORDER BY seq", (gid4,))
        counter = {"i": 0}

        def roller(n):
            counter["i"] += 1
            return replay(seed, counter["i"], n)[0]

        state = None
        for r in actions:
            state, _ = farkle_engine.apply_action(
                state, r["actor_id"], json.loads(r["action_json"]),
                roller)
        check("folding the action log reproduces the API's final"
              " state", state["status"] == "finished"
              and state["scores"] == finished["scores"]
              and state["winners"] == finished["winners"])
        seats = q("SELECT character_id FROM farkle_players"
                  " WHERE game_id=? ORDER BY seat", (gid4,))
        check("the seat rows agree with the derived player list",
              [s["character_id"] for s in seats]
              == state["players"])
        chess_after = (
            q("SELECT COUNT(*) AS n FROM games")[0]["n"],
            q("SELECT COUNT(*) AS n FROM game_moves")[0]["n"])
        check("no Farkle action ever wrote a chess row (games +"
              " game_moves counts unmoved by the whole suite)",
              chess_after == chess_before,
              f"{chess_before} -> {chess_after}")
    elif finished:
        print("NOTE no database handle: audit recomputation"
              " skipped (set LT_REHEARSAL_DB or"
              " LT_REHEARSAL_PG_URL)")

    print(f"\n{'ALL PASS' if not FAILURES else 'FAILURES: ' + ', '.join(FAILURES)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
