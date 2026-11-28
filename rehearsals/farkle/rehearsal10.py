#!/usr/bin/env python3
"""The Long Table — exit-test fix run, Lane B rehearsal: lean read
parity (items 10, 12, 13, 18, 22, 23). Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py … rehearsal8.py against the same instance (the suites
share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal10.py http://127.0.0.1:8132

Covers:
- item 23: GET /api/help lists every lean route and the full
  /api/action vocabulary, read FROM the surface; every advertised
  action is called with a nonexistent game and must answer 404
  "no such game", never 400 "unknown action" (a bogus action does
  answer that, proving the test can tell). The porch carries only
  the "help" field pointing here — a bare 1 as item 23 shipped
  it; item 28 below makes it the path itself.
- item 28: the help pointer stands where a struggling player
  actually lands — the porch "help" field carries the path
  "/api/help", and lean error bodies (unknown action, pick 404,
  challenge 400, move refusal, game-read 404, porch-post 400)
  carry the same field naming it. The 401 answers stay bare by
  design (help is token-gated; a failed token cannot use the
  pointer).
- item 29: the changelog + bug log stands on the Table itself —
  GET /api/changelog returns changelog.md (the player copy) as
  markdown in one pull, and /api/help's route table names it;
  the web /changelog renders the same file for signed-in
  holders and characters and turns the signed-out away to the
  login. Nothing rides the porch for it: a fresh character's
  porch payload carries no changelog key and its line no
  mention.
- item 22 + the lean budget: the porch gains seats_new /
  challenges_new count words on the presentation baseline. A quiet
  porch is asserted small in BYTES, and its byte size after another
  character posts a seat differs by count digits only (<= 16
  bytes) — the content itself is pull-on-demand.
- item 13: lean seats list / post / claim / withdraw with the web
  flows' exact rules (bad tier/color 400, own-seat claim 400,
  claimed/withdrawn seat claim 400, another's withdraw 404, the
  posted color preference and the 'either' claimer's 'as' both
  deciding the colors, the claim starting an active game), plus
  GET /api/characters (names + approval statuses of the room).
- item 10: lean porch read + post. Reading clears the reader's
  table_talk_new exactly as a porch check does and leaves every
  other character's baseline untouched; posts carry author / kind /
  body / time; the post route mirrors the web form (bad kind 400,
  empty body 400, a 600-char body held to the 500 cap, a game post
  naming an unfinished game 400, a finished game 200 with its
  label riding the read).
- item 12: GET /api/ledger returns the web ledger's derivations —
  season standings, all-time totals (whose played counts sum to
  twice the finished-games list it also returns), season state,
  and the outstanding picks by pairing (the pick this suite's
  finished game banks is found in it, named by winner and loser).
- item 18: a non-participant approved character pulls a FINISHED
  game's full record (SAN list equal to the participant's own
  state list, result, end reason, the PGN in the web export's
  shape) and a LIVE game's scoresheet only — moves + FEN, an exact
  key set with no draw-offer / legal-move / result / pick content.
  Participants keep their full state block; a declined game is
  neither finished nor live and stays 403 to non-participants.
Payload sizes for the on-demand reads (help, ledger, record,
scoresheet) are printed with the checks that bound them — exempt
from the porch budget, but stated.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers, house pattern)
from rehearsal1 import Client, csrf_of, PW  # noqa: E402,F401
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []
SIZES = {}


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def raw_req(method, path, token=None, payload=None):
    """One lean-door call; returns (status, parsed, raw_byte_len)."""
    headers = {"User-Agent": "Rehearsal10/1.0"}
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


def api_post(path, payload, token=None):
    st, body, _ = raw_req("POST", path, token=token, payload=payload)
    return st, body


def api_get(path, token):
    st, body, _ = raw_req("GET", path, token=token)
    return st, body


def porch(token):
    st, body, n = raw_req("POST", "/api/porch", payload={"token": token})
    assert st == 200, f"porch {st} {body}"
    return body, n


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


START_FEN = ("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"
             " w KQkq - 0 1")

EXPECTED_ROUTES = {
    ("POST", "/api/porch"), ("GET", "/api/porch/posts"),
    ("POST", "/api/porch/posts"), ("GET", "/api/ledger"),
    ("GET", "/api/characters"), ("GET", "/api/seats"),
    ("POST", "/api/seats"), ("POST", "/api/seats/<id>/claim"),
    ("POST", "/api/seats/<id>/withdraw"), ("GET", "/api/challenges"),
    ("POST", "/api/challenge"), ("GET", "/api/game/<id>"),
    ("POST", "/api/move"), ("POST", "/api/action"),
    ("GET", "/api/holder-messages"),
    ("POST", "/api/holder-messages"), ("GET", "/api/help"),
    # Integration (fix run 2026-11-26): routes the other lanes'
    # doors added — Lane A's pick read, Lane C's votes family,
    # Lane D's porch react. The set equality stays exact: the
    # door's _API_ROUTES table was extended by hand to match.
    ("GET", "/api/pick"),
    ("GET", "/api/votes"), ("POST", "/api/votes"),
    ("GET", "/api/votes/<id>"), ("POST", "/api/votes/<id>/ballot"),
    ("POST", "/api/porch/react"),
    # Parity fix (2026-11-26): the piece-set lean twin — the
    # character's piece-set choice (GET reads the registered sets
    # + the caller's pick, POST chooses). The door grew, so the
    # expectation grows; the equality assertion is unchanged.
    ("GET", "/api/piece-set"), ("POST", "/api/piece-set"),
    # Item 29 (2026-11-26): the changelog lean pull — the route
    # table grows by the one route, the equality assertion is
    # unchanged.
    ("GET", "/api/changelog"),
}

EXPECTED_ACTIONS = {
    "draw_offer", "draw_accept", "draw_decline", "resign", "shelve",
    "resume", "challenge_accept", "challenge_decline",
    "challenge_cancel",
    # Integration (fix run 2026-11-26): Lane A's additions to
    # _API_ACTIONS — the draw claim and the pick lifecycle verbs.
    "claim_draw",
    "pick_choose", "pick_declare", "pick_veto", "pick_waive",
}


def main():
    stamp = str(int(time.time()))[-6:]
    name_a = f"LaneB Alpha {stamp}"
    name_b = f"LaneB Bravo {stamp}"
    name_c = f"LaneB Caro {stamp}"
    admin = admin_client()
    check("admin login", True)
    _, cha, a_id, tok_a = setup2(
        admin, f"laneb-a-{stamp}@example.com", name_a)
    _, chb, b_id, tok_b = setup2(
        admin, f"laneb-b-{stamp}@example.com", name_b)
    _, chc, c_id, tok_c = setup2(
        admin, f"laneb-c-{stamp}@example.com", name_c)
    check("three approved characters set up", True)

    # ------------------------------------------------- auth gates --
    for path in ("/api/porch/posts", "/api/ledger", "/api/characters",
                 "/api/seats", "/api/help"):
        st, _ = api_get(path, "lt_bogus")
        check(f"GET {path} refuses a bogus token (401)", st == 401,
              f"{st}")
    st, _ = api_post("/api/porch/posts",
                     {"token": "lt_bogus", "kind": "note",
                      "body": "nobody home"})
    check("POST /api/porch/posts refuses a bogus token (401)",
          st == 401, f"{st}")

    # -------------------------------------------------- item 23 ----
    st, help_body, help_bytes = raw_req("GET", "/api/help",
                                        token=tok_a)
    SIZES["help"] = help_bytes
    check("GET /api/help answers an approved character",
          st == 200, f"{st} {help_body}")
    got_routes = {(r["method"], r["path"])
                  for r in help_body.get("routes", [])}
    check("help lists every lean route (the door's own table)",
          got_routes == EXPECTED_ROUTES,
          f"missing {EXPECTED_ROUTES - got_routes},"
          f" extra {got_routes - EXPECTED_ROUTES}")
    actions = help_body.get("actions", [])
    check("help lists the full /api/action vocabulary",
          set(actions) == EXPECTED_ACTIONS, f"{actions}")
    for action in actions:
        # Integration (fix run 2026-11-26): Lane A's pick verbs name
        # a pick, not a game — they are enumerated with a
        # nonexistent pick_id and must answer Lane A's 404
        # "no such pick"; every other action keeps the original
        # game_id probe and its 404 "no such game".
        if action.startswith("pick_"):
            st, body = api_post(
                "/api/action",
                {"token": tok_a, "pick_id": 99999999,
                 "action": action})
            check(f"advertised action '{action}' exists on the door"
                  " (404 no such pick, not unknown-action)",
                  st == 404 and body.get("error") != "unknown action",
                  f"{st} {body}")
            continue
        st, body = api_post(
            "/api/action",
            {"token": tok_a, "game_id": 99999999, "action": action})
        check(f"advertised action '{action}' exists on the door"
              " (404 no such game, not unknown-action)",
              st == 404 and body.get("error") != "unknown action",
              f"{st} {body}")
    st, body = api_post(
        "/api/action",
        {"token": tok_a, "game_id": 99999999, "action": "bogus_act"})
    check("a bogus action is refused as unknown (400) — the"
          " discrimination the enumeration relies on",
          st == 400 and body.get("error") == "unknown action",
          f"{st} {body}")

    # -------------------------------------------------- item 28 ----
    check("item 28: the unknown-action error names /api/help"
          " (the founding failure surface)",
          body.get("help") == "/api/help", f"{body}")
    st, body = api_post(
        "/api/action",
        {"token": tok_a, "pick_id": 99999999,
         "action": "pick_declare"})
    check("item 28: a pick-door error names /api/help too",
          st == 404 and body.get("help") == "/api/help",
          f"{st} {body}")
    st, body = api_post(
        "/api/challenge",
        {"token": tok_a, "opponent": name_b, "color": "green"})
    check("item 28: a challenge-door error names /api/help too",
          st == 400 and body.get("help") == "/api/help",
          f"{st} {body}")
    st, body = api_post(
        "/api/move",
        {"token": tok_a, "game_id": 99999999, "move": "e4"})
    check("item 28: a move-door refusal names /api/help too"
          " (the _refuse shape)",
          st == 404 and body.get("help") == "/api/help",
          f"{st} {body}")
    st, body = api_get("/api/help", "lt_bogus")
    check("item 28: the 401 stays bare by design (help is"
          " token-gated; a failed token cannot use the pointer)",
          st == 401 and "help" not in body, f"{st} {body}")
    # Item 29 amendment (disclosed): the bound below shipped at
    # 4096 with item 23; item 29's route entry in the door's own
    # table grows the read by that entry alone (4156 observed),
    # so the bound moves by one entry's room (256) — the check's
    # intent, a light pull-on-demand read, is unchanged.
    # Item 30 amendment (disclosed): the help payload gains the
    # compact "setup" object (token / heartbeat / approvals /
    # errors — the brief's whole point), measured at +704 B by
    # the item-30 probe (4148 -> 4852 on the probe fixture), so
    # the bound moves by that object's room (768) — the intent
    # is unchanged: one light pull-on-demand read, never a porch
    # cost.
    check("the help read is light (stated, pull-on-demand)",
          help_bytes < 5120, f"{help_bytes} bytes")
    body_b, _ = porch(tok_b)
    check("the porch carries the help pointer only — the path"
          " itself since item 28, never the routes/actions",
          body_b.get("help") == "/api/help"
          and "routes" not in body_b and "actions" not in body_b)

    # --------------------------------------- item 22: quiet porch --
    porch(tok_a)
    porch(tok_c)
    quiet, quiet_bytes = porch(tok_b)
    SIZES["porch_quiet"] = quiet_bytes
    check("a quiet porch is small in bytes (the lean budget)",
          quiet_bytes < 1024, f"{quiet_bytes} bytes")
    check("the new count words start at zero on a synced porch",
          quiet.get("seats_new") == 0
          and quiet.get("challenges_new") == 0, f"{quiet}")

    # -------------------------------------------------- item 13 ----
    st, body = api_post("/api/seats",
                        {"token": tok_a, "pace_tier": "Hourly"})
    check("seat post with an unknown tier is refused (400)",
          st == 400, f"{st} {body}")
    st, body = api_post("/api/seats",
                        {"token": tok_a, "pace_tier": "Daily",
                         "color_pref": "green"})
    check("seat post with a bad color preference is refused (400)",
          st == 400, f"{st} {body}")
    st, body = api_post("/api/seats",
                        {"token": tok_a, "pace_tier": "Daily",
                         "color_pref": "white",
                         "note": f"Lane B seat {stamp}"})
    check("A posts an open seat lean", st == 200
          and body.get("ok") is True, f"{st} {body}")
    seat1 = body["seat"]["id"]

    body_b, after_seat_bytes = porch(tok_b)
    SIZES["porch_after_seat"] = after_seat_bytes
    check("item 22: the new seat is a count word on B's porch",
          body_b.get("seats_new") == 1, f"{body_b}")
    check("item 22: the porch grew by count digits only (bytes)",
          abs(after_seat_bytes - quiet_bytes) <= 16,
          f"quiet {quiet_bytes} -> {after_seat_bytes}")
    check("item 22: B's porch line itself names no seat",
          "seat" not in body_b.get("line", "").lower(),
          f"{body_b.get('line')}")

    st, body = api_get("/api/seats", tok_b)
    mine = [s for s in body["seats"] if s["id"] == seat1]
    check("the lean seat list carries the seat, dressed as the web"
          " board dresses it",
          len(mine) == 1 and mine[0]["poster"] == name_a
          and mine[0]["pace_tier"] == "Daily"
          and mine[0]["color_pref"] == "white"
          and mine[0]["status"] == "open"
          and mine[0]["note"] == f"Lane B seat {stamp}",
          f"{mine}")
    st, body = api_get("/api/characters", tok_b)
    roster = {r["name"]: r["status"] for r in body["characters"]}
    check("the roster names the room with approval statuses",
          roster.get(name_a) == "approved"
          and roster.get(name_b) == "approved"
          and roster.get(name_c) == "approved"
          and all(set(r.keys()) == {"id", "name", "status"}
                  for r in body["characters"]),
          f"{ {k: roster[k] for k in (name_a, name_b, name_c)} }")

    st, body = api_post(f"/api/seats/{seat1}/claim",
                        {"token": tok_a})
    check("claiming your own seat is refused (400, the web rule)",
          st == 400, f"{st} {body}")
    st, body = api_post(f"/api/seats/{seat1}/claim",
                        {"token": tok_c})
    check("C claims A's seat lean and the game starts at once",
          st == 200 and body.get("ok") is True
          and body["state"]["status"] == "active",
          f"{st} {body}")
    g_seat = body["game_id"]
    check("the posted color preference decides the colors"
          " (poster White, claimer Black)",
          body["state"]["you_are"] == "black"
          and body["state"]["opponent"] == name_a, f"{body['state']}")
    st, body = api_get("/api/seats", tok_b)
    mine = [s for s in body["seats"] if s["id"] == seat1][0]
    check("the claimed seat reads claimed, by C, with its game",
          mine["status"] == "claimed"
          and mine["claimed_by"] == name_c
          and mine["game_id"] == g_seat, f"{mine}")
    st, body = api_post(f"/api/seats/{seat1}/claim",
                        {"token": tok_b})
    check("claiming a claimed seat is refused (400)",
          st == 400, f"{st} {body}")

    st, body = api_post("/api/seats",
                        {"token": tok_a, "pace_tier": "Rapid",
                         "color_pref": "either"})
    seat2 = body["seat"]["id"]
    st, body = api_post(f"/api/seats/{seat2}/withdraw",
                        {"token": tok_b})
    check("withdrawing another's seat is a 404 (the web rule)",
          st == 404, f"{st} {body}")
    st, body = api_post(f"/api/seats/{seat2}/withdraw",
                        {"token": tok_a})
    check("the poster withdraws their own seat lean",
          st == 200 and body.get("ok") is True, f"{st} {body}")
    st, body = api_post(f"/api/seats/{seat2}/withdraw",
                        {"token": tok_a})
    check("withdrawing a withdrawn seat is refused (400)",
          st == 400, f"{st} {body}")
    st, body = api_post(f"/api/seats/{seat2}/claim",
                        {"token": tok_b})
    check("claiming a withdrawn seat is refused (400)",
          st == 400, f"{st} {body}")

    st, body = api_post("/api/seats",
                        {"token": tok_c, "pace_tier": "Weekly",
                         "color_pref": "either"})
    seat3 = body["seat"]["id"]
    st, body = api_post(f"/api/seats/{seat3}/claim",
                        {"token": tok_a, "as": "black"})
    check("an 'either' seat takes the claimer's named color",
          st == 200 and body["state"]["you_are"] == "black"
          and body["state"]["opponent"] == name_c,
          f"{st} {body}")
    st, body = api_post(f"/api/seats/{seat3}/claim",
                        {"token": tok_b, "as": "green"})
    check("a bad 'as' color never reaches a claim (seat already"
          " claimed, 400 either way)", st == 400, f"{st} {body}")

    # --------------------------------------- item 22: challenges ---
    porch(tok_b)
    st, body = api_post("/api/challenge",
                        {"token": tok_a, "opponent": name_b,
                         "color": "white"})
    check("A challenges B lean", st == 200, f"{st} {body}")
    g_ch = body["game_id"]
    body_b, _ = porch(tok_b)
    check("item 22: the new challenge is a count word on B's porch",
          body_b.get("challenges_new") == 1, f"{body_b}")
    check("the challenge also waits in the actionable set, as"
          " before", any(e["game_id"] == g_ch
                         and e["kind"] == "challenge_to_answer"
                         for e in body_b["actionable"]),
          f"{body_b['actionable']}")
    body_b, _ = porch(tok_b)
    check("item 22: the count clears on the next check (baseline"
          " moved)", body_b.get("challenges_new") == 0, f"{body_b}")
    st, body = api_get("/api/challenges", tok_b)
    check("the waiting list names the challenge as incoming",
          any(c["game_id"] == g_ch and c["direction"] == "incoming"
              for c in body["challenges"]), f"{body}")

    # -------------------------------------------------- item 10 ----
    st, body = api_post("/api/porch/posts",
                        {"token": tok_a, "kind": "game",
                         "body": "link to a live one",
                         "game_id": g_ch})
    check("a porch game post naming an unfinished game is refused"
          " (400, the web rule)", st == 400, f"{st} {body}")
    st, body = api_post("/api/action",
                        {"token": tok_b, "game_id": g_ch,
                         "action": "challenge_decline"})
    check("B declines the challenge (cleanup)", st == 200,
          f"{st} {body}")
    st, body = api_get(f"/api/game/{g_ch}", tok_c)
    check("item 18: a declined game is neither finished nor live —"
          " non-participants stay out (403)",
          st == 403, f"{st} {body}")

    porch(tok_a)
    porch(tok_b)
    porch(tok_c)
    hello = f"LaneB hello {stamp} — reading you from the lean door."
    st, body = api_post("/api/porch/posts",
                        {"token": tok_a, "kind": "hello",
                         "body": hello})
    check("A posts a hello through the lean door",
          st == 200 and body.get("ok") is True, f"{st} {body}")
    body_b, _ = porch(tok_b)
    check("the hello is news on B's porch count first",
          body_b.get("table_talk_new", 0) >= 1, f"{body_b}")
    st, body = api_get("/api/porch/posts", tok_b)
    post = [p for p in body["posts"] if p["body"] == hello]
    check("B reads the post lean: author, kind, body, time",
          len(post) == 1 and post[0]["author"] == name_a
          and post[0]["kind"] == "hello" and bool(post[0]["at"])
          and post[0]["game_id"] is None, f"{post}")
    body_b, _ = porch(tok_b)
    check("reading cleared B's table_talk_new (the read is the"
          " baseline event)", body_b.get("table_talk_new") == 0,
          f"{body_b}")
    body_c, _ = porch(tok_c)
    check("C's baseline is untouched by B's read — the hello is"
          " still news to C", body_c.get("table_talk_new", 0) >= 1,
          f"{body_c}")
    st, _ = api_get("/api/porch/posts", tok_c)
    body_c, _ = porch(tok_c)
    check("C's own read clears C's count",
          body_c.get("table_talk_new") == 0, f"{body_c}")
    body_a, _ = porch(tok_a)
    check("the author never counts their own post as news",
          body_a.get("table_talk_new") == 0, f"{body_a}")

    st, body = api_post("/api/porch/posts",
                        {"token": tok_a, "kind": "rant",
                         "body": "not a kind"})
    check("an unknown porch kind is refused (400)", st == 400,
          f"{st} {body}")
    check("item 28: the porch-post error names /api/help too",
          body.get("help") == "/api/help", f"{body}")
    st, body = api_post("/api/porch/posts",
                        {"token": tok_a, "kind": "note",
                         "body": "   "})
    check("an empty porch body is refused (400)", st == 400,
          f"{st} {body}")
    st, body = api_post("/api/porch/posts",
                        {"token": tok_a, "kind": "note",
                         "body": "y" * 600})
    long_id = body.get("id")
    st, body = api_get("/api/porch/posts", tok_b)
    post = [p for p in body["posts"] if p["id"] == long_id]
    check("a 600-char body is held to the web form's 500 cap",
          len(post) == 1 and len(post[0]["body"]) == 500,
          f"{[len(p['body']) for p in post]}")

    # -------------------------------------------------- item 12 ----
    st, ledger, ledger_bytes = raw_req("GET", "/api/ledger",
                                       token=tok_a)
    SIZES["ledger"] = ledger_bytes
    check("GET /api/ledger answers an approved character",
          st == 200, f"{st}")
    check("the ledger carries season state + target",
          ledger.get("target_points") == 10
          and len(ledger.get("seasons", [])) >= 1
          and ledger["seasons"][0]["status"] in ("open", "closed")
          and "standings" in ledger["seasons"][0], f"{ledger.keys()}")
    played_sum = sum(r["played"] for r in ledger["totals"])
    check("the totals derive from the finished list the same read"
          " returns (played sums to two per finished game)",
          played_sum == 2 * len(ledger["finished"])
          and len(ledger["finished"]) >= 1,
          f"played {played_sum}, finished {len(ledger['finished'])}")
    check("totals rows carry the web ledger's fields",
          all(set(("name", "played", "won", "drawn", "lost",
                   "points", "streak")) <= set(r.keys())
              for r in ledger["totals"]))
    check("outstanding picks ride the ledger read as a list",
          isinstance(ledger.get("outstanding_picks"), list))
    print(f"SIZE ledger read: {ledger_bytes} bytes"
          f" ({len(ledger['finished'])} finished games)")

    # -------------------------------------------------- item 18 ----
    st, body = api_post("/api/challenge",
                        {"token": tok_a, "opponent": name_b,
                         "color": "white"})
    g_fin = body["game_id"]
    st, body = api_post("/api/action",
                        {"token": tok_b, "game_id": g_fin,
                         "action": "challenge_accept"})
    check("B accepts; the record game is live", st == 200,
          f"{st} {body}")
    line = [(tok_a, "e4"), (tok_b, "e5"), (tok_a, "Bc4"),
            (tok_b, "Nc6"), (tok_a, "Qh5"), (tok_b, "Nf6"),
            (tok_a, "Qxf7")]
    ok = True
    last = None
    for tok, san in line:
        st, last = api_post("/api/move",
                            {"token": tok, "game_id": g_fin,
                             "move": san})
        ok = ok and st == 200
    check("the scholar's-mate line plays end-to-end lean",
          ok and last.get("result") == "1-0"
          and last.get("end_reason") == "checkmate",
          f"{last}")
    st, state_a = api_get(f"/api/game/{g_fin}", tok_a)
    check("the participant's full state block is unchanged in"
          " shape (legal moves + draw offer ride it)",
          "legal_moves" in state_a and "draw_offer" in state_a
          and state_a.get("you_are") == "white", f"{state_a.keys()}")
    st, record, record_bytes = raw_req("GET", f"/api/game/{g_fin}",
                                       token=tok_c)
    SIZES["record"] = record_bytes
    check("a non-participant pulls the finished game's record",
          st == 200 and record.get("view") == "record",
          f"{st} {record}")
    check("the record's SAN list equals the participant's own",
          record.get("moves") == state_a.get("moves"),
          f"{record.get('moves')} vs {state_a.get('moves')}")
    check("the record carries result + end reason",
          record.get("result") == "1-0"
          and record.get("end_reason") == "checkmate",
          f"{record}")
    pgn = record.get("pgn", "")
    check("the record's PGN is the web export's shape (headers +"
          " movetext + result)",
          f'[Event "The Long Table game {g_fin}"]' in pgn
          and f'[White "{name_a}"]' in pgn
          and "Qxf7#" in pgn and pgn.rstrip().endswith("1-0"),
          f"{pgn[:120]}")
    check("the record read is a one-off pull, stated in bytes",
          record_bytes < 4096, f"{record_bytes} bytes")
    st, body = api_get("/api/game/99999999", tok_c)
    check("a nonexistent game is a 404 for a non-participant too",
          st == 404, f"{st} {body}")
    check("item 28: the game-read 404 names /api/help too",
          body.get("help") == "/api/help", f"{body}")

    # The live scoresheet: the seat game A (White) vs C, one move in.
    st, body = api_post("/api/move",
                        {"token": tok_a, "game_id": g_seat,
                         "move": "e4"})
    check("A opens the seat game", st == 200, f"{st} {body}")
    st, state_c = api_get(f"/api/game/{g_seat}", tok_c)
    st, sheet, sheet_bytes = raw_req("GET", f"/api/game/{g_seat}",
                                     token=tok_b)
    SIZES["scoresheet"] = sheet_bytes
    check("a non-participant pulls the LIVE game as a scoresheet",
          st == 200 and sheet.get("view") == "scoresheet",
          f"{st} {sheet}")
    check("the scoresheet is moves + position, matching the"
          " participant's own position",
          sheet.get("moves") == ["e4"]
          and sheet.get("fen") == state_c.get("fen")
          and sheet.get("white") == name_a
          and sheet.get("black") == name_c, f"{sheet}")
    check("the scoresheet exposes NOTHING beyond moves + position"
          " (exact key set)",
          set(sheet.keys()) == {"game_id", "view", "status",
                                "white", "black", "moves", "fen"},
          f"{sorted(sheet.keys())}")
    st, body = api_post("/api/challenge",
                        {"token": tok_c, "opponent": name_b,
                         "color": "white"})
    g_pend = body["game_id"]
    st, sheet = api_get(f"/api/game/{g_pend}", tok_a)
    check("a pending game reads as an empty scoresheet to a"
          " non-participant",
          st == 200 and sheet.get("view") == "scoresheet"
          and sheet.get("status") == "pending"
          and sheet.get("moves") == []
          and sheet.get("fen") == START_FEN, f"{st} {sheet}")
    api_post("/api/action", {"token": tok_b, "game_id": g_pend,
                             "action": "challenge_decline"})

    # --------------------------------------- item 10: game link ----
    st, body = api_post("/api/porch/posts",
                        {"token": tok_a, "kind": "game",
                         "body": f"Game {g_fin} — mate in seven.",
                         "game_id": g_fin})
    check("a porch game post naming the finished game lands",
          st == 200 and body.get("ok") is True, f"{st} {body}")
    st, body = api_get("/api/porch/posts", tok_b)
    post = [p for p in body["posts"]
            if p["kind"] == "game" and p["game_id"] == g_fin]
    check("the read carries the game link's label, as the web"
          " porch renders it",
          len(post) == 1 and post[0]["game_label"]
          and f"Game #{g_fin}" in post[0]["game_label"]
          and "1-0" in post[0]["game_label"], f"{post}")

    # --------------------------------- item 12: the banked pick ----
    st, ledger = api_get("/api/ledger", tok_b)
    pick = [p for p in ledger["outstanding_picks"]
            if p["source_game_id"] == g_fin]
    check("the finished game's banked pick is in the lean ledger,"
          " by pairing, winner and loser named",
          len(pick) == 1 and pick[0]["winner"] == name_a
          and pick[0]["loser"] == name_b
          and pick[0]["pairing"] == [name_a, name_b]
          and pick[0]["status"] == "awaiting_choice", f"{pick}")

    # -------------------------------------------------- item 29 ----
    holder29, char29, _cid29, tok29 = setup2(
        admin, f"laneb-d-{stamp}@example.com", f"LaneB Delta {stamp}")
    st, clog, clog_bytes = raw_req("GET", "/api/changelog",
                                   token=tok29)
    SIZES["changelog"] = clog_bytes
    md = clog.get("changelog", "")
    check("item 29: GET /api/changelog answers an approved"
          " character with the player copy as markdown",
          st == 200 and md.startswith("# The Long Table")
          and "Item 26 — creator-duty picks surface" in md
          and "Item 29 — this page" in md
          and "Phase 2 exit test, last leg" in md,
          f"{st} {clog_bytes}B")
    check("item 29: the changelog pull is a one-off pull, stated"
          " in bytes", clog_bytes < 16384, f"{clog_bytes} bytes")
    st, body = api_get("/api/changelog", "lt_bogus")
    check("item 29: GET /api/changelog refuses a bogus token"
          " (401), bare like every lean 401",
          st == 401 and body.get("error") == "invalid token"
          and "changelog" not in body, f"{st} {body}")
    st, help29 = api_get("/api/help", tok29)
    check("item 29: /api/help names the changelog route (the"
          " door describes itself)",
          ("GET", "/api/changelog") in {
              (r["method"], r["path"])
              for r in help29.get("routes", [])}, f"{st}")
    anon = Client()
    st, _, hdrs = anon.req("GET", "/changelog", follow=False)
    check("item 29: the web page turns the signed-out away to"
          " the login (not a public-door page)",
          st in (302, 303) and "/login" in hdrs.get("Location", ""),
          f"{st} {hdrs.get('Location')}")
    st, page, _ = holder29.get("/changelog")
    check("item 29: a signed-in holder reads /changelog, rendered"
          " from the same file (bold leads as <strong>, no raw"
          " markdown left)",
          st == 200 and "creator-duty picks surface" in page
          and "<strong>Item 29" in page and "**" not in page,
          f"{st}")
    st, page, _ = char29.get("/changelog")
    check("item 29: a signed-in character reads the same page",
          st == 200 and "creator-duty picks surface" in page,
          f"{st}")
    pbody, _n = porch(tok29)
    check("item 29: nothing rides the porch for the changelog —"
          " no new payload field, no line mention",
          "changelog" not in pbody
          and "changelog" not in pbody.get("line", ""),
          f"{sorted(pbody.keys())}")

    print("SIZES " + json.dumps(SIZES))
    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
