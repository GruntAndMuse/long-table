#!/usr/bin/env python3
"""Long Table — API rehearsal (the porch light + lean move door).

Covers: token auth (bad token 401, missing fields), the porch shape
(kind-named, actionable-set only, freshness anchor), the move door
(wrong turn 400, illegal 400, non-player 403, legal move lands with
canonical SAN + new FEN, porch flips after the move), and that API
moves appear in the web record (the PGN) — one game, one record.

The completion (owner ruling 2026-11-19 13:03): the lean position
endpoint (shape + derived FEN on a known line, legal moves, 401/403),
the move response's state block (equal to a follow-up position read),
and /api/action parity — draw offer named by the opponent's porch,
decline clears it, accept ends the game drawn, accept-with-no-offer
409, the offerer answering their own offer 403, unknown action 400,
shelve/resume round trip, resign ends the game.

The completion (Phase 2 item 3, the union shape — the co-designer's
letter of 2026-11-21): the porch line itself — always present,
"nothing waiting" when empty, a waiting game rendered with id /
opponent / kind / move number / last move, the per-line Pacific
freshness anchor with seconds, the table-talk trailing clause
(nonzero only, clearing once seen, never for one's own posts), the
shelved-game-resuming kind, the game-ending kind (news to the
player who did not end it, clearing once seen), and the D8
badge-absence on the porch.

The completion (Phase 2 item 7 — challenges through the lean door,
and the fifth piece): issuing a challenge via POST /api/challenge
(by display name and by id; duplicate / unknown / self / bad-color
refusals), the waiting list via GET /api/challenges (both
directions), answering via /api/action (challenge_accept /
challenge_decline / challenge_cancel — wrong-side 403s, answered
challenges 409), an accepted lean challenge playing end-to-end
through the lean doors only, the winner-picks gate refusing and
spending at the lean creation door exactly as at the web door
(settled pick -> the other hand's creation 409; the designated
creator's creation spends it and the named first move binds at the
lean move door), and error answers carrying the state block on
/api/move and /api/action — a player's refusals settle what
happened in the same answer (the dropped-call retry reads its own
first attempt in the refusal's state), while a non-player's 403
and a no-such-game 404 carry no state at all.

Usage: rehearsal-api.py <base_url>   (env: LT_ADMIN_EMAIL/PASSWORD)
"""
import json
import os
import re
import sys
import time
import urllib.request
import urllib.parse
import urllib.error
import http.cookiejar

sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client, csrf_of, PW, check machinery)
from rehearsal1 import Client, csrf_of, PW  # noqa: E402

BASE = sys.argv[1].rstrip("/")
ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({extra})" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


def api(path, payload=None, token=None, raw_token_header=False):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "RehearsalAPI/1.0"})
    if raw_token_header:
        req.add_header("X-Character-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def api_get(path, token=None, use_param=False):
    url = BASE + path
    headers = {"User-Agent": "RehearsalAPI/1.0"}
    if use_param:
        url += ("&" if "?" in url else "?") + \
            urllib.parse.urlencode({"token": token})
    req = urllib.request.Request(url, headers=headers)
    if token and not use_param:
        req.add_header("X-Character-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def setup_character_token(admin, holder_email, name):
    """Like rehearsal1.setup_character but returns the raw token too."""
    st, html, _ = admin.get("/admin")
    admin.post("/admin/holders",
               {"email": holder_email, "password": PW,
                "csrf": csrf_of(html)}, follow=False)
    holder = Client()
    holder.post("/login", {"email": holder_email, "password": PW},
                follow=False)
    st, html, _ = holder.get("/dashboard")
    st, _, hdrs = holder.post(
        "/characters", {"name": name, "about": f"{name}, API rehearsal.",
                        "csrf": csrf_of(html)}, follow=False)
    cid = int(re.search(r"/characters/(\d+)",
                        hdrs.get("Location", "")).group(1))
    st, html, _ = holder.get(f"/characters/{cid}")
    csrf = csrf_of(html)
    holder.post(f"/characters/{cid}/approve", {"csrf": csrf}, follow=False)
    st, html, _ = holder.post(f"/characters/{cid}/issue-token",
                              {"csrf": csrf})
    token = re.search(r'<code class="token">([^<]+)</code>', html).group(1)
    char = Client()
    char.post("/character-login", {"token": token}, follow=False)
    return holder, char, cid, token


def main():
    stamp = str(int(time.time()))[-6:]
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW}, follow=False)
    check("admin login", st in (302, 303), f"status={st}")

    _, alpha, alpha_id, alpha_tok = setup_character_token(
        admin, f"api-a-{stamp}@example.com", f"ApiAlpha {stamp}")
    _, bravo, bravo_id, bravo_tok = setup_character_token(
        admin, f"api-b-{stamp}@example.com", f"ApiBravo {stamp}")
    _, charlie, charlie_id, charlie_tok = setup_character_token(
        admin, f"api-c-{stamp}@example.com", f"ApiCharlie {stamp}")
    check("three characters with tokens", True)

    # --- auth discipline ---------------------------------------------------
    st, body = api("/api/porch", {"token": "lt_bogus"})
    check("porch refuses a bogus token (401)", st == 401, f"{st} {body}")
    st, body = api("/api/porch", {})
    check("porch refuses a missing token (401)", st == 401, f"{st} {body}")
    st, body = api("/api/move", {"token": "lt_bogus", "game_id": 1,
                                 "move": "e4"})
    check("move refuses a bogus token (401)", st == 401, f"{st} {body}")

    # --- a game to play -----------------------------------------------------
    from rehearsal1 import challenge, accept
    gid = challenge(alpha, bravo_id, "white")
    st, body = api("/api/porch", {"token": bravo_tok})
    kinds = [e["kind"] for e in body.get("actionable", [])]
    check("porch names the waiting challenge",
          st == 200 and "challenge_to_answer" in kinds, f"{st} {body}")
    check("porch is freshness-anchored", bool(body.get("as_of")))
    st, body = api("/api/porch", {"token": alpha_tok})
    check("challenger's porch does not list own challenge",
          st == 200 and body.get("waiting_on_you") == 0, f"{st} {body}")
    accept(bravo, gid)

    # --- the move door -------------------------------------------------------
    st, body = api("/api/move", {"token": bravo_tok, "game_id": gid,
                                 "move": "e5"})
    check("wrong-turn API move refused (400)",
          st == 400 and "not your move" in body.get("error", ""),
          f"{st} {body}")
    st, body = api("/api/move", {"token": charlie_tok, "game_id": gid,
                                 "move": "e4"})
    check("non-player API move refused (403)", st == 403, f"{st} {body}")
    st, body = api("/api/move", {"token": alpha_tok, "game_id": gid,
                                 "move": "e5"})
    check("illegal API move refused (400)", st == 400, f"{st} {body}")
    st, body = api("/api/move", {"token": alpha_tok, "game_id": gid,
                                 "move": "e4"})
    check("legal API move lands", st == 200 and body.get("played") == "e4"
          and body.get("to_move", "").startswith("ApiBravo"),
          f"{st} {body}")
    fen_after_e4 = body.get("fen", "")

    st, body = api("/api/porch", {"token": bravo_tok})
    mine = [e for e in body.get("actionable", []) if e["game_id"] == gid]
    check("porch flips to the mover after the move",
          st == 200 and len(mine) == 1 and mine[0]["kind"] == "your_move"
          and mine[0]["last_move"] == "e4"
          and mine[0]["fen"] == fen_after_e4, f"{st} {body}")
    st, body = api("/api/porch", {}, token=alpha_tok, raw_token_header=True)
    check("header token works; mover's porch now quiet",
          st == 200 and body.get("waiting_on_you") == 0, f"{st} {body}")

    st, body = api("/api/move", {"token": bravo_tok, "game_id": gid,
                                 "move": "e5"})
    check("reply move lands via API", st == 200
          and body.get("played") == "e5", f"{st} {body}")

    # --- one game, one record: the API moves are in the PGN ------------------
    st, html, _ = alpha.get(f"/games/{gid}/pgn")
    check("API moves appear in the game's PGN",
          st == 200 and "1. e4 e5" in html, f"status={st}")

    # --- the lean position endpoint -----------------------------------------
    import chess
    board = chess.Board()
    for s in ("e4", "e5"):
        board.push_san(s)
    st, body = api_get(f"/api/game/{gid}", token="lt_bogus")
    check("position refuses a bogus token (401)", st == 401,
          f"{st} {body}")
    st, body = api_get(f"/api/game/{gid}", token=charlie_tok)
    # Item 18 (fix run Lane B, 2026-11-26; the players carried live
    # pulls 3-0): the pre-item-18 participants-only refusal is
    # superseded for LIVE games — a non-participant now reads the
    # scoresheet view (moves + FEN, nothing else). The full boundary
    # (finished records, exact key set, declined games stay 403) is
    # rehearsed in rehearsal10.py.
    check("position gives a non-participant the scoresheet only"
          " (item 18)", st == 200
          and body.get("view") == "scoresheet"
          and body.get("moves") == ["e4", "e5"]
          and body.get("fen") == board.fen()
          and "draw_offer" not in body
          and "legal_moves" not in body,
          f"{st} {body}")
    st, body = api_get(f"/api/game/{gid}", token=alpha_tok)
    check("position shape + derived FEN on a known line",
          st == 200 and body.get("fen") == board.fen()
          and body.get("moves") == ["e4", "e5"]
          and body.get("side_to_move") == "white"
          and body.get("you_are") == "white"
          and body.get("move_number") == 2
          and "Nf3" in body.get("legal_moves", [])
          and body.get("draw_offer", {}).get("pending") is False
          and bool(body.get("as_of")) and bool(body.get("last_activity")),
          f"{st} {body}")
    st, body = api_get(f"/api/game/{gid}", token=alpha_tok,
                       use_param=True)
    check("position token works as a query parameter", st == 200,
          f"{st} {body}")

    # --- the move response carries the new state -----------------------------
    st, body = api("/api/move", {"token": alpha_tok, "game_id": gid,
                                 "move": "Nf3"})
    blk = body.get("state", {})
    check("move lands (Nf3) carrying its state block",
          st == 200 and body.get("played") == "Nf3"
          and blk.get("fen") == body.get("fen")
          and blk.get("side_to_move") == "black"
          and blk.get("move_number") == 2, f"{st} {body}")
    st, pos = api_get(f"/api/game/{gid}", token=bravo_tok)
    check("move-response state equals the follow-up position read",
          st == 200 and pos.get("fen") == blk.get("fen")
          and pos.get("moves") == blk.get("moves")
          and pos.get("you_are") == "black", f"{st} {pos}")
    check("legal moves contain the reply then played",
          "Nc6" in pos.get("legal_moves", []), f"{pos}")
    st, body = api("/api/move", {"token": bravo_tok, "game_id": gid,
                                 "move": "Nc6"})
    check("the listed reply lands (Nc6)", st == 200
          and body.get("played") == "Nc6", f"{st} {body}")

    # --- /api/action: the draw flow -------------------------------------------
    st, body = api("/api/action", {"token": alpha_tok, "game_id": gid,
                                   "action": "draw_accept"})
    check("accept with no offer pending refused (409)", st == 409,
          f"{st} {body}")
    st, body = api("/api/action", {"token": alpha_tok, "game_id": gid,
                                   "action": "dance"})
    check("unknown action refused (400)", st == 400, f"{st} {body}")
    st, body = api("/api/action", {"token": charlie_tok, "game_id": gid,
                                   "action": "resign"})
    check("non-participant action refused (403)", st == 403,
          f"{st} {body}")
    st, body = api("/api/action", {"token": "lt_bogus", "game_id": gid,
                                   "action": "resign"})
    check("action refuses a bogus token (401)", st == 401,
          f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid,
                                   "action": "draw_offer"})
    check("draw offer via API lands",
          st == 200 and body.get("state", {}).get("draw_offer", {})
          .get("pending") is True, f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid,
                                   "action": "draw_accept"})
    check("offerer answering their own offer refused (403)",
          st == 403, f"{st} {body}")
    st, body = api("/api/porch", {"token": alpha_tok})
    mine = [e for e in body.get("actionable", []) if e["game_id"] == gid]
    check("the porch names the API draw offer",
          st == 200 and len(mine) == 1
          and mine[0]["kind"] == "draw_offer_to_answer", f"{st} {body}")
    st, body = api("/api/action", {"token": alpha_tok, "game_id": gid,
                                   "action": "draw_decline"})
    check("decline via API clears the offer",
          st == 200 and body.get("state", {}).get("draw_offer", {})
          .get("pending") is False, f"{st} {body}")
    api("/api/action", {"token": alpha_tok, "game_id": gid,
                        "action": "draw_offer"})
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid,
                                   "action": "draw_accept"})
    check("accept via API ends the game drawn",
          st == 200 and body.get("state", {}).get("status") == "finished"
          and body.get("state", {}).get("result") == "1/2-1/2",
          f"{st} {body}")

    # --- /api/action: shelve / resume / resign on a second game ----------------
    gid2 = challenge(bravo, alpha_id, "white")
    accept(alpha, gid2)
    st, body = api("/api/action", {"token": alpha_tok, "game_id": gid2,
                                   "action": "shelve"})
    check("shelve via API",
          st == 200 and body.get("state", {}).get("status") == "shelved",
          f"{st} {body}")
    st, body = api("/api/move", {"token": bravo_tok, "game_id": gid2,
                                 "move": "e4"})
    check("a move in a shelved game is refused (400)", st == 400,
          f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid2,
                                   "action": "resume"})
    check("resume via API",
          st == 200 and body.get("state", {}).get("status") == "active",
          f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid2,
                                   "action": "resign"})
    check("resign via API ends the game (white resigns, 0-1)",
          st == 200 and body.get("state", {}).get("status") == "finished"
          and body.get("state", {}).get("result") == "0-1",
          f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid2,
                                   "action": "shelve"})
    check("shelving a finished game refused (409)", st == 409,
          f"{st} {body}")

    # --- the porch light, completed (Phase 2 item 3, the union shape) -------
    # The co-designer's shape (her letter of 2026-11-21): one line per
    # character, always present ("nothing waiting" when empty); per
    # waiting game — id, opponent display name, kind, move number,
    # last move SAN; a freshness anchor per line, live-computed,
    # Pacific with seconds in the line + UTC ISO 8601 in the payload;
    # the table-talk count as a trailing clause only when nonzero;
    # and no D8 plate on the porch (badge-free by the ruling).
    from rehearsal1 import csrf_for
    ANCHOR = re.compile(
        r"as of (Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|"
        r"Sunday), (January|February|March|April|May|June|July|"
        r"August|September|October|November|December) \d{1,2}, \d{4}, "
        r"\d{1,2}:\d{2}:\d{2} (AM|PM) (PST|PDT)$")

    st, body = api("/api/porch", {"token": charlie_tok})
    line = body.get("line", "")
    check("porch line: nothing waiting, always present",
          st == 200 and line.startswith("ApiCharlie")
          and "nothing waiting" in line
          and body.get("waiting_on_you") == 0
          and body.get("table_talk_new") == 0
          and "table-talk" not in line
          and bool(ANCHOR.search(line)), f"{st} {body}")
    check("porch carries no D8 plate (badge-free porch)",
          not any(k in body for k in ("badge", "plate", "champion"))
          and "champion" not in line.lower(), f"{body}")
    check("porch as_of is UTC ISO 8601",
          str(body.get("as_of", "")).endswith("+00:00"), f"{body}")

    gid3 = challenge(alpha, bravo_id, "white")
    accept(bravo, gid3)
    api("/api/move", {"token": alpha_tok, "game_id": gid3, "move": "e4"})
    st, body = api("/api/porch", {"token": bravo_tok})
    line = body.get("line", "")
    mine = [e for e in body.get("actionable", []) if e["game_id"] == gid3]
    check("porch line: a waiting game in the union shape",
          st == 200 and len(mine) == 1
          and mine[0]["kind"] == "your_move"
          and mine[0]["opponent"].startswith("ApiAlpha")
          and mine[0]["move_number"] == 1
          and mine[0]["last_move"] == "e4"
          and f"Game {gid3} vs ApiAlpha" in line
          and "your move, move 1, last e4" in line
          and bool(ANCHOR.search(line)), f"{st} {body}")

    # Table talk: a porch post by bravo is news to alpha — once.
    st, _, _ = bravo.post("/porch", {
        "kind": "note", "body": "Porch-light rehearsal post.",
        "csrf": csrf_for(bravo, "/porch")}, follow=False)
    check("porch post lands (web door)", st in (302, 303), f"{st}")
    st, body = api("/api/porch", {"token": alpha_tok})
    check("table-talk count rides the line as a trailing clause",
          st == 200 and body.get("table_talk_new") == 1
          and "and 1 new table-talk post" in body.get("line", ""),
          f"{st} {body}")
    st, body = api("/api/porch", {"token": alpha_tok})
    check("table-talk news clears once seen",
          st == 200 and body.get("table_talk_new") == 0
          and "table-talk" not in body.get("line", ""), f"{st} {body}")
    st, body = api("/api/porch", {"token": bravo_tok})
    check("own porch post is not news to its author",
          st == 200 and body.get("table_talk_new") == 0, f"{st} {body}")

    # Shelved, on your move: the resumption is what waits on you.
    api("/api/action", {"token": bravo_tok, "game_id": gid3,
                        "action": "shelve"})
    st, body = api("/api/porch", {"token": alpha_tok})
    check("shelved game on the opponent's move stays dark",
          st == 200 and not [e for e in body.get("actionable", [])
                              if e["game_id"] == gid3], f"{st} {body}")
    st, body = api("/api/porch", {"token": bravo_tok})
    mine = [e for e in body.get("actionable", []) if e["game_id"] == gid3]
    check("porch names the shelved game resuming",
          st == 200 and len(mine) == 1
          and mine[0]["kind"] == "shelved_resuming"
          and "shelved game resuming" in body.get("line", ""),
          f"{st} {body}")
    api("/api/action", {"token": bravo_tok, "game_id": gid3,
                        "action": "resume"})

    # A game ending is news to the player who did not end it — once.
    api("/api/action", {"token": bravo_tok, "game_id": gid3,
                        "action": "resign"})
    st, body = api("/api/porch", {"token": alpha_tok})
    mine = [e for e in body.get("actionable", []) if e["game_id"] == gid3]
    check("porch names the game ending, with its result",
          st == 200 and len(mine) == 1
          and mine[0]["kind"] == "game_ending"
          and mine[0]["result"] == "1-0"
          and "game ending 1-0" in body.get("line", "")
          and "last e4" in body.get("line", ""), f"{st} {body}")
    st, body = api("/api/porch", {"token": alpha_tok})
    check("the ending clears once seen",
          st == 200 and not [e for e in body.get("actionable", [])
                              if e["game_id"] == gid3], f"{st} {body}")
    st, body = api("/api/porch", {"token": bravo_tok})
    check("own resignation is not news to the resigner",
          st == 200 and not [e for e in body.get("actionable", [])
                              if e["game_id"] == gid3], f"{st} {body}")

    # --- challenges through the lean door (Phase 2 item 7) ------------------
    # A fresh pairing (alpha <-> charlie: no finished games, no picks).
    st, body = api("/api/challenge", {"token": "lt_bogus",
                                      "opponent": charlie_id})
    check("challenge refuses a bogus token (401)", st == 401,
          f"{st} {body}")
    st, body = api("/api/challenge",
                   {"token": alpha_tok, "opponent": f"ApiCharlie {stamp}",
                    "color": "black"})
    gid_c1 = body.get("game_id")
    blk = body.get("state", {})
    check("lean challenge issued by display name, colors honored",
          st == 200 and body.get("ok") is True and gid_c1
          and blk.get("status") == "pending"
          and blk.get("you_are") == "black"
          and blk.get("opponent", "").startswith("ApiCharlie"),
          f"{st} {body}")
    st, body = api_get("/api/challenges", token=charlie_tok)
    mine = [e for e in body.get("challenges", [])
            if e["game_id"] == gid_c1]
    check("waiting list: the challenged side sees it incoming",
          st == 200 and len(mine) == 1
          and mine[0]["direction"] == "incoming"
          and mine[0]["you_are"] == "white"
          and mine[0]["opponent"].startswith("ApiAlpha"),
          f"{st} {body}")
    st, body = api_get("/api/challenges", token=alpha_tok, use_param=True)
    mine = [e for e in body.get("challenges", [])
            if e["game_id"] == gid_c1]
    check("waiting list: the challenger sees it outgoing (param token)",
          st == 200 and len(mine) == 1
          and mine[0]["direction"] == "outgoing", f"{st} {body}")
    st, body = api_get("/api/challenges", token=bravo_tok)
    check("waiting list: a third party's list is empty of it",
          st == 200 and not [e for e in body.get("challenges", [])
                              if e["game_id"] == gid_c1], f"{st} {body}")
    st, body = api_get("/api/challenges", token="lt_bogus")
    check("waiting list refuses a bogus token (401)", st == 401,
          f"{st} {body}")
    st, body = api("/api/porch", {"token": charlie_tok})
    mine = [e for e in body.get("actionable", []) if e["game_id"] == gid_c1]
    check("the porch names the lean-issued challenge",
          st == 200 and len(mine) == 1
          and mine[0]["kind"] == "challenge_to_answer", f"{st} {body}")
    st, body = api("/api/challenge", {"token": charlie_tok,
                                      "opponent": alpha_id})
    check("a second waiting challenge in the pairing refused (409),"
          " carrying the waiting game's state",
          st == 409 and "already waiting" in body.get("error", "")
          and body.get("state", {}).get("game_id") == gid_c1
          and body.get("state", {}).get("status") == "pending",
          f"{st} {body}")
    st, body = api("/api/challenge", {"token": alpha_tok,
                                      "opponent": "No Such Player"})
    check("challenge to an unknown name refused (400)", st == 400,
          f"{st} {body}")
    st, body = api("/api/challenge",
                   {"token": alpha_tok, "opponent": f"ApiAlpha {stamp}"})
    check("a challenge to yourself refused (400)", st == 400,
          f"{st} {body}")
    st, body = api("/api/challenge", {"token": alpha_tok,
                                      "opponent": charlie_id,
                                      "color": "green"})
    check("a bad color refused (400)", st == 400, f"{st} {body}")
    st, body = api("/api/action", {"token": alpha_tok, "game_id": gid_c1,
                                   "action": "challenge_accept"})
    check("the challenger may not accept their own challenge (403),"
          " with the state block",
          st == 403 and body.get("state", {}).get("status") == "pending",
          f"{st} {body}")
    st, body = api("/api/action", {"token": charlie_tok, "game_id": gid_c1,
                                   "action": "challenge_cancel"})
    check("the challenged player may not withdraw it (403)", st == 403,
          f"{st} {body}")
    st, body = api("/api/action", {"token": charlie_tok, "game_id": gid_c1,
                                   "action": "challenge_decline"})
    check("decline via the lean door lands",
          st == 200 and body.get("state", {}).get("status") == "declined",
          f"{st} {body}")
    st, body = api("/api/action", {"token": charlie_tok, "game_id": gid_c1,
                                   "action": "challenge_accept"})
    check("accepting a declined challenge refused (409), with state",
          st == 409 and body.get("state", {}).get("status") == "declined",
          f"{st} {body}")
    st, body = api("/api/challenge", {"token": alpha_tok,
                                      "opponent": charlie_id,
                                      "color": "white"})
    gid_c2 = body.get("game_id")
    check("lean challenge issued by character id",
          st == 200 and gid_c2 and gid_c2 != gid_c1, f"{st} {body}")
    st, body = api("/api/action", {"token": alpha_tok, "game_id": gid_c2,
                                   "action": "challenge_cancel"})
    check("the challenger withdraws via the lean door",
          st == 200 and body.get("state", {}).get("status") == "cancelled",
          f"{st} {body}")
    st, body = api("/api/challenge", {"token": alpha_tok,
                                      "opponent": charlie_id})
    gid_c3 = body.get("game_id")
    st, body = api("/api/action", {"token": charlie_tok, "game_id": gid_c3,
                                   "action": "challenge_accept"})
    check("accept via the lean door starts the game",
          st == 200 and body.get("state", {}).get("status") == "active"
          and body.get("state", {}).get("side_to_move") == "white",
          f"{st} {body}")
    st, body = api("/api/move", {"token": alpha_tok, "game_id": gid_c3,
                                 "move": "e4"})
    ok_moves = st == 200 and body.get("played") == "e4"
    st, body = api("/api/move", {"token": charlie_tok, "game_id": gid_c3,
                                 "move": "e5"})
    ok_moves = ok_moves and st == 200 and body.get("played") == "e5"
    check("the lean-accepted game plays through the lean door",
          ok_moves, f"{st} {body}")
    st, body = api("/api/action", {"token": charlie_tok, "game_id": gid_c3,
                                   "action": "resign"})
    check("and finishes through the lean door (black resigns, 1-0)",
          st == 200 and body.get("state", {}).get("status") == "finished"
          and body.get("state", {}).get("result") == "1-0",
          f"{st} {body}")

    # --- the pick gate at the lean door (bravo <-> charlie) -----------------
    st, body = api("/api/challenge", {"token": bravo_tok,
                                      "opponent": charlie_id,
                                      "color": "white"})
    gid_p1 = body.get("game_id")
    api("/api/action", {"token": charlie_tok, "game_id": gid_p1,
                        "action": "challenge_accept"})
    st, body = api("/api/action", {"token": charlie_tok, "game_id": gid_p1,
                                   "action": "resign"})
    check("a lean-door game ends decisively and banks the pick",
          st == 200 and body.get("state", {}).get("result") == "1-0",
          f"{st} {body}")
    st, html, _ = bravo.get("/character")
    m = re.search(r"/picks/(\d+)/choose", html)
    pid = int(m.group(1)) if m else None
    stp = None
    if pid:
        stp, _, _ = bravo.post(
            f"/picks/{pid}/choose",
            {"privilege": "first_move", "move": "d4",
             "csrf": csrf_for(bravo, "/character")}, follow=False)
    check("the winner settles the pick: charlie opens, first move d4",
          pid is not None and stp in (302, 303), f"pid={pid} st={stp}")
    st, body = api("/api/challenge", {"token": bravo_tok,
                                      "opponent": charlie_id})
    check("the settled pick refuses the other hand at the lean door"
          " (409)",
          st == 409 and "to open" in body.get("error", ""), f"{st} {body}")
    st, body = api("/api/challenge", {"token": charlie_tok,
                                      "opponent": bravo_id,
                                      "color": "white"})
    gid_p2 = body.get("game_id")
    st2, body2 = api("/api/action", {"token": bravo_tok, "game_id": gid_p2,
                                     "action": "challenge_accept"})
    check("the designated creator's lean challenge spends the pick"
          " and starts",
          st == 200 and gid_p2 and st2 == 200
          and body2.get("state", {}).get("status") == "active",
          f"{st} {body} / {st2} {body2}")
    st, body = api("/api/move", {"token": charlie_tok, "game_id": gid_p2,
                                 "move": "e4"})
    check("the named first move binds at the lean move door (400),"
          " with the state block",
          st == 400 and "d4" in body.get("error", "")
          and body.get("state", {}).get("game_id") == gid_p2,
          f"{st} {body}")
    st, body = api("/api/move", {"token": charlie_tok, "game_id": gid_p2,
                                 "move": "d4"})
    check("the named move itself lands", st == 200
          and body.get("played") == "d4", f"{st} {body}")

    # --- error answers carry the state block (the fifth piece) --------------
    st, body = api("/api/move", {"token": charlie_tok, "game_id": gid_p2,
                                 "move": "c4"})
    blk = body.get("state", {})
    check("wrong-turn refusal carries the state (side to move, moves)",
          st == 400 and "not your move" in body.get("error", "")
          and blk.get("side_to_move") == "black"
          and blk.get("moves") == ["d4"], f"{st} {body}")
    st, body = api("/api/move", {"token": bravo_tok, "game_id": gid_p2,
                                 "move": "e4"})
    check("illegal-move refusal carries the state",
          st == 400 and body.get("state", {}).get("game_id") == gid_p2,
          f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid_p2,
                                   "action": "dance"})
    check("unknown-action refusal carries the state for a player",
          st == 400 and body.get("state", {}).get("game_id") == gid_p2,
          f"{st} {body}")
    st, body = api("/api/action", {"token": alpha_tok, "game_id": gid_p2,
                                   "action": "resign"})
    check("a non-player's refusal carries NO state (403)",
          st == 403 and "state" not in body, f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": 999999,
                                   "action": "resign"})
    check("a no-such-game refusal carries NO state (404)",
          st == 404 and "state" not in body, f"{st} {body}")
    st, body = api("/api/action", {"token": bravo_tok, "game_id": gid_p2,
                                   "action": "draw_accept"})
    check("a state refusal (409) carries the state",
          st == 409 and body.get("state", {}).get("status") == "active",
          f"{st} {body}")
    st, body = api("/api/move", {"token": bravo_tok, "game_id": gid_p2,
                                 "move": "d5"})
    landed = st == 200 and body.get("played") == "d5"
    st, body = api("/api/move", {"token": bravo_tok, "game_id": gid_p2,
                                 "move": "d5"})
    check("the dropped-call case: the retry's refusal shows the first"
          " attempt landed",
          landed and st == 400
          and "not your move" in body.get("error", "")
          and body.get("state", {}).get("moves") == ["d4", "d5"],
          f"{st} {body}")
    st, body = api("/api/move", {"token": alpha_tok, "game_id": gid_c3,
                                 "move": "Nf3"})
    blk = body.get("state", {})
    check("a finished game's refusal carries its final state",
          st == 400 and "not active" in body.get("error", "")
          and blk.get("status") == "finished"
          and blk.get("result") == "1-0"
          and blk.get("moves") == ["e4", "e5"], f"{st} {body}")

    print()
    if FAILS:
        print(f"API REHEARSAL FAILED: {len(FAILS)} check(s): {FAILS}")
        sys.exit(1)
    print("API REHEARSAL PASSED: porch light + lean doors verified"
          " (moves, actions, challenges, error-state block).")


if __name__ == "__main__":
    main()
