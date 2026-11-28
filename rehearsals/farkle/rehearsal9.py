#!/usr/bin/env python3
"""The Long Table — fix-run Lane A rehearsal (items 11, 14, 2, 9).
Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py, rehearsal3.py, rehearsal4.py, rehearsal5.py,
rehearsal6.py, rehearsal7.py and rehearsal8.py against the same
instance (the suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal9.py http://127.0.0.1:8131

Optional: LT_REHEARSAL_DB=/tmp/lane-a.db enables item 2's aged-pick
checks (the suite backdates one pick_rights.created_at in the local
SQLite rehearsal DB — the only way to age a pick inside a rehearsal
run; on backends without a file DB those checks report as skipped
and the fresh-pick zero case still asserts).

Covers:
- item 11: claim_fifty / claim_threefold in the lean state block;
  claim_draw on /api/action with the web flow's exact validation
  (active game, player to move only, the claim must mechanically
  hold) for both threefold and fifty-move claims, end to end lean.
- item 14: GET /api/pick (own open picks; one pick by id, parties
  only) and pick_choose / pick_declare / pick_veto / pick_waive on
  /api/action with the web flows' exact rules — wrong party, wrong
  status, bad terms, the one-veto-per-pairing-per-season limit, the
  empty-declare waiving the naming, and a settled pick spending at
  creation with its stake enforced at the lean move door.
- item 2: a fresh pick shows picks_owed 0 on the winner's porch
  (the settled loser's side of a fresh pick is item 26's case);
  a pick unsettled for >4h shows picks_owed >= 1 and the
  'owed >4h' line clause on BOTH the winner's and the loser's
  porch; the porch payload grows by a bounded delta only
  (bytes asserted; item 27 amends the duty-holder's bound —
  the count-word-only bound now binds the non-holder).
- item 26: a SETTLED pick's designated creator sees the duty on
  their porch — picks_owed counts it (no aging: no choice is
  pending on a settled pick) and an actionable entry of kind
  pick_to_open names the pick and the pairing, so
  waiting_on_you >= 1; the other side of the pairing and
  uninvolved players see no change. Both creator shapes assert
  (loser-creator via the first_move privilege, winner-creator
  via game + declare). These checks need no LT_REHEARSAL_DB, so
  unlike item 2's aged checks they run on every backend.
- item 27: an AGED unsettled pick names its DUTY-HOLDER in the
  actionable list — pick_to_choose for the winner in
  awaiting_choice, pick_to_declare for the loser in
  awaiting_loser_declaration — under the same 4h gate as item
  2's count (an unaged pick names nobody and counts for
  nobody, asserted on every backend); the non-holder keeps the
  count with no actionable; the line's '>4h' clause counts the
  unsettled component only, so a creator-duty-only porch
  (item 26) never claims aging; and a porch holding BOTH
  components shows the total in picks_owed while the clause
  counts the unsettled one (the components necessarily come
  from different pairings: a new game in a pairing supersedes
  — waives — its unsettled pick). The aged checks ride the
  same LT_REHEARSAL_DB backdating as item 2's.
- item 9: exhibition challenges on BOTH creation doors — the game
  plays, records and is marked exhibition (state block, games list,
  game page, ledger finished list); no season link (season points
  unchanged), no all-time standings effect, no pick banked, and the
  pick gate untouched in both directions: an exhibition challenge
  by the NON-designated creator succeeds while a settled pick
  stands, spends nothing, waives nothing, and the designated
  creator's return game afterwards spends the pick exactly as
  before. Payload sizes asserted (lean budget).
"""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402
from rehearsal1 import Client, csrf_of, csrf_for, PW  # noqa: E402
from rehearsal1 import challenge, accept, play, act  # noqa: E402
from rehearsal1 import fifty_move_sequence  # noqa: E402
from rehearsal2 import setup2, row_points  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]
DB_PATH = os.environ.get("LT_REHEARSAL_DB")

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def api_raw(path, payload=None, method="POST", token=None):
    data = json.dumps(payload or {}).encode() if method == "POST" else None
    headers = {"Content-Type": "application/json",
               "User-Agent": "Rehearsal9/1.0"}
    if token:
        headers["X-Character-Token"] = token
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, json.loads(raw.decode()), len(raw)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode()), len(raw)
        except Exception:
            return e.code, {"raw": raw.decode()}, len(raw)


def api(path, payload=None, token=None):
    st, body, _ = api_raw(path, payload, token=token)
    return st, body


def api_get(path, token=None):
    st, body, _ = api_raw(path, method="GET", token=token)
    return st, body


def lean_challenge(tok, opp_id, color="white", exhibition=False):
    payload = {"token": tok, "opponent": opp_id, "color": color}
    if exhibition:
        payload["exhibition"] = True
    return api("/api/challenge", payload)


def lean_act(tok, gid, action, extra=None):
    payload = {"token": tok, "game_id": gid, "action": action}
    if extra:
        payload.update(extra)
    return api("/api/action", payload)


def lean_move(tok, gid, san):
    return api("/api/move", {"token": tok, "game_id": gid, "move": san})


def lean_pick(tok, action, pid, extra=None):
    payload = {"token": tok, "action": action, "pick_id": pid}
    if extra:
        payload.update(extra)
    return api("/api/action", payload)


def get_picks(tok):
    st, body = api_get("/api/pick", token=tok)
    assert st == 200, f"pick list {st}"
    return body["picks"]


def get_pick(tok, pid):
    return api_get(f"/api/pick?pick_id={pid}", token=tok)


def porch(tok):
    return api_raw("/api/porch", {"token": tok})


def state(tok, gid):
    st, body, n = api_raw(f"/api/game/{gid}", method="GET", token=tok)
    assert st == 200, f"state {st}"
    return body, n


def decisive(creator, opp, opp_id, color="white"):
    """A quick decisive game through the web door: the opponent
    resigns unmoved; the creator wins and banks the pairing's pick."""
    gid = challenge(creator, opp_id, color)
    accept(opp, gid)
    act(opp, gid, "resign")
    return gid


def ledger_points(char_client, name):
    st, html, _ = char_client.get("/ledger")
    assert st == 200, f"ledger {st}"
    totals = html.split("All-time totals")[1].split("Finished games")[0]
    season = html.split("<h2>Season ")[1]
    season = "<h2>Season " + season.split("<h2>All-time")[0]
    return row_points(totals, name), row_points(season, name)


def web_exhibition_challenge(char, opp_id, color="white"):
    st, html, _ = char.get("/games/new")
    st, _, hdrs = char.post(
        "/games", {"opponent": str(opp_id), "color": color,
                   "exhibition": "1", "csrf": csrf_of(html)},
        follow=False)
    assert st in (302, 303), f"web exhibition create {st}"
    return int(re.search(r"/games/(\d+)", hdrs.get("Location", "")).group(1))


def main():
    stamp = str(int(time.time()))[-6:]
    PIA, QUINN = f"Pia {stamp}", f"Quinn {stamp}"
    SANA, TOMAS = f"Sana {stamp}", f"Tomas {stamp}"
    UMA, VIK = f"Uma {stamp}", f"Vik {stamp}"
    WREN, ZED = f"Wren {stamp}", f"Zed {stamp}"
    RHEA = f"Rhea {stamp}"
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW}, follow=False)
    check("admin login", st in (302, 303), f"status={st}")
    _, pia, pia_id, pia_tok = setup2(admin, f"r9-p-{stamp}@example.com", PIA)
    _, quinn, quinn_id, quinn_tok = setup2(
        admin, f"r9-q-{stamp}@example.com", QUINN)
    _, sana, sana_id, sana_tok = setup2(
        admin, f"r9-s-{stamp}@example.com", SANA)
    _, tomas, tomas_id, tomas_tok = setup2(
        admin, f"r9-t-{stamp}@example.com", TOMAS)
    _, uma, uma_id, uma_tok = setup2(admin, f"r9-u-{stamp}@example.com", UMA)
    _, vik, vik_id, vik_tok = setup2(admin, f"r9-v-{stamp}@example.com", VIK)
    _, wren, wren_id, wren_tok = setup2(
        admin, f"r9-w-{stamp}@example.com", WREN)
    _, zed, zed_id, zed_tok = setup2(admin, f"r9-z-{stamp}@example.com", ZED)
    _, rhea, rhea_id, rhea_tok = setup2(
        admin, f"r9-r-{stamp}@example.com", RHEA)

    # ================= item 14 + 9: settled pick, then exhibition ====
    g1 = decisive(pia, quinn, quinn_id)
    picks = get_picks(pia_tok)
    check("item14: winner's open pick listed lean",
          len(picks) == 1 and picks[0]["status"] == "awaiting_choice"
          and picks[0]["you_are"] == "winner"
          and picks[0]["source_game_id"] == g1,
          f"picks={picks}")
    pid = picks[0]["pick_id"] if picks else -1
    st, body = get_pick(quinn_tok, pid)
    check("item14: loser reads the same pick lean",
          st == 200 and body["pick"]["you_are"] == "loser"
          and body["pick"]["winner"] == PIA
          and body["pick"]["designated_creator"] is None)
    st, _ = get_pick(rhea_tok, pid)
    check("item14: a third party cannot read the pick (403)", st == 403)
    st, _ = api_get("/api/pick", token="bogus-token")
    check("item14: pick read refuses a bad token (401)", st == 401)
    st, _ = get_pick(pia_tok, 999999)
    check("item14: unknown pick is 404", st == 404)

    st, _ = lean_pick(quinn_tok, "pick_choose", pid,
                      {"privilege": "game"})
    check("item14: loser cannot choose (400, web rule)", st == 400)
    st, _ = lean_pick(pia_tok, "pick_choose", pid,
                      {"privilege": "bogus"})
    check("item14: bogus privilege refused (400)", st == 400)
    st, body = lean_pick(pia_tok, "pick_choose", pid,
                         {"privilege": "first_move", "move": "e4"})
    pk = body.get("pick", {})
    check("item14: winner chooses first_move lean",
          st == 200 and pk.get("status") == "awaiting_game"
          and pk.get("declared_move") == "e4"
          and pk.get("declared_for") == QUINN
          and pk.get("designated_creator_id") == quinn_id,
          f"pick={pk}")
    st, _ = lean_pick(pia_tok, "pick_choose", pid,
                      {"privilege": "game"})
    check("item14: a settled pick cannot be re-chosen (400)", st == 400)

    # Item 2, zero case: a fresh pick owes the WINNER nothing
    # yet. (The pick above is already settled with Quinn as its
    # designated creator — the loser's side of it is item 26's
    # case, asserted immediately below.)
    st, fresh_porch, fresh_bytes = porch(pia_tok)
    check("item2: fresh pick — winner porch picks_owed 0",
          st == 200 and fresh_porch.get("picks_owed") == 0
          and "owed >4h" not in fresh_porch.get("line", ""))
    check("item26: the non-creator's porch names no duty",
          not any(e.get("kind") == "pick_to_open"
                  for e in fresh_porch.get("actionable", [])))

    # Item 26: Quinn holds the creator duty for the settled pick
    # (first_move privilege: the loser opens the next game). Her
    # porch must count it and name it in actionable, so a
    # heartbeat's waiting_on_you trigger fires on it.
    st, body, duty_bytes = porch(quinn_tok)
    duty = [e for e in body.get("actionable", [])
            if e.get("kind") == "pick_to_open"]
    check("item26: creator-duty pick counts in the creator's"
          " picks_owed", st == 200 and body.get("picks_owed", 0) >= 1,
          f"picks_owed={body.get('picks_owed')}")
    check("item26: creator's actionable names the pick and the"
          " pairing, and waiting_on_you counts it",
          len(duty) == 1 and duty[0].get("pick_id") == pid
          and duty[0].get("opponent") == PIA
          and duty[0].get("winner") == PIA
          and body.get("waiting_on_you", 0) >= 1
          and f"Pick {pid} vs {PIA}" in body.get("line", ""),
          f"duty={duty}")
    check("lean budget: a porch carrying one creator duty stays"
          " small (<800 bytes)", 0 < duty_bytes < 800,
          f"bytes={duty_bytes}")
    # Item 27 (the sibling wart): this porch's ONLY owed pick is
    # the unaged creator duty — its line must not claim '>4h'.
    check("item27: creator-duty-only line carries no '>4h'"
          " (the settled duty is unaged)",
          "owed >4h" not in body.get("line", ""),
          f"line={body.get('line')}")

    # Item 9: exhibition while a SETTLED pick stands. Pia is not the
    # designated creator (Quinn is) — a season challenge from her
    # would be refused 409 by the gate; the exhibition must succeed
    # and leave the gate and the pick exactly as they were.
    tot_before, seas_before = ledger_points(pia, PIA)
    st, body = lean_challenge(pia_tok, quinn_id, exhibition=True)
    check("item9: exhibition challenge by the non-designated creator"
          " succeeds (gate not consulted)",
          st == 200 and body.get("ok"), f"st={st} body={body}")
    ex_gid = body.get("game_id")
    ex_state, ex_bytes = state(pia_tok, ex_gid) if ex_gid else ({}, 0)
    check("item9: lean state block marks the exhibition",
          ex_state.get("exhibition") is True)
    check("lean budget: state block stays compact",
          0 < ex_bytes < 1500, f"bytes={ex_bytes}")
    st, _ = lean_act(quinn_tok, ex_gid, "challenge_accept")
    check("item9: exhibition accepts lean", st == 200)
    st, body = lean_act(quinn_tok, ex_gid, "resign")
    check("item9: exhibition plays and finishes lean",
          st == 200 and body.get("state", {}).get("result") == "1-0")
    st, body = get_pick(pia_tok, pid)
    check("item9: exhibition spent nothing — pick still awaiting_game",
          st == 200 and body["pick"]["status"] == "awaiting_game"
          and body["pick"]["next_game_id"] is None)
    check("item9: exhibition banked no second pick",
          len(get_picks(pia_tok)) == 1 and len(get_picks(quinn_tok)) == 1)
    tot_after, seas_after = ledger_points(pia, PIA)
    check("item9: standings untouched by the exhibition result"
          " (all-time and season)",
          tot_before == tot_after and seas_before == seas_after,
          f"tot {tot_before}->{tot_after} seas {seas_before}->{seas_after}")
    st, html, _ = pia.get("/games")
    check("item9: games list marks the exhibition",
          st == 200 and "exhibition" in html)
    st, html, _ = pia.get(f"/games/{ex_gid}")
    check("item9: game page marks the exhibition",
          st == 200 and "Exhibition game" in html)
    st, html, _ = pia.get("/ledger")
    check("item9: ledger finished list marks the exhibition",
          st == 200 and "(exhibition)" in html)

    # The return game: the designated creator opens it and the pick
    # spends, its stake enforced at the lean move door.
    g_ret = challenge(quinn, pia_id, "white")
    accept(pia, g_ret)
    st, body = get_pick(pia_tok, pid)
    check("item9+14: return game spends the pick as before",
          st == 200 and body["pick"]["status"] == "spent"
          and body["pick"]["next_game_id"] == g_ret)
    st, _ = lean_move(quinn_tok, g_ret, "d4")
    check("item14: the pick's stake refuses a different first move"
          " lean (400)", st == 400)
    st, body = lean_move(quinn_tok, g_ret, "e4")
    check("item14: the named first move is accepted lean",
          st == 200 and body.get("played") == "e4")
    st, _ = lean_act(pia_tok, g_ret, "resign")
    check("item14: return game finishes; winner banks the next pick",
          st == 200 and len(get_picks(quinn_tok)) == 1)
    qpick = get_picks(quinn_tok)
    if qpick:
        st, body = lean_pick(quinn_tok, "pick_waive", qpick[0]["pick_id"])
        check("item14: winner waives lean",
              st == 200 and body["pick"]["status"] == "waived")
    check("item14: waived pick leaves the open list",
          get_picks(quinn_tok) == [])

    # ================= item 2 + 27: the aged pick, both porches ====
    g2 = decisive(pia, quinn, quinn_id)
    aged = get_picks(pia_tok)
    aged_pid = aged[0]["pick_id"] if aged else -1
    # Item 27, the unaged negative (asserts on every backend): a
    # fresh unsettled pick names nobody — the 4h gate binds the
    # actionable exactly as it binds the count, on both porches.
    st, body, _ = porch(pia_tok)
    check("item27: unaged unsettled pick — the winner's porch"
          " counts nothing and names no duty",
          st == 200 and body.get("picks_owed") == 0
          and not any(e.get("kind") in ("pick_to_choose",
                                        "pick_to_declare")
                      for e in body.get("actionable", [])),
          f"body={body}")
    st, body, _ = porch(quinn_tok)
    check("item27: unaged unsettled pick — the loser's porch"
          " counts nothing either",
          st == 200 and body.get("picks_owed") == 0,
          f"body={body}")
    if DB_PATH and os.path.exists(DB_PATH):
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE pick_rights SET created_at=%s WHERE id=%s"
                     .replace("%s", "?"),
                     ("2020-01-01T00:00:00+00:00", aged_pid))
        conn.commit()
        conn.close()
        st, body, aged_bytes = porch(pia_tok)
        check("item2: pick owed >4h surfaces on the WINNER's porch",
              st == 200 and body.get("picks_owed", 0) >= 1
              and "owed >4h" in body.get("line", ""), f"body={body}")
        choose = [e for e in body.get("actionable", [])
                  if e.get("kind") == "pick_to_choose"]
        check("item27: aged awaiting_choice names the WINNER's"
              " duty — pick_to_choose, pick and pairing named,"
              " waiting_on_you counts it",
              len(choose) == 1
              and choose[0].get("pick_id") == aged_pid
              and choose[0].get("opponent") == QUINN
              and choose[0].get("winner") == PIA
              and body.get("waiting_on_you", 0) >= 1
              and f"Pick {aged_pid} vs {QUINN} — choose the"
              " pick's terms" in body.get("line", ""),
              f"choose={choose}")
        delta = aged_bytes - fresh_bytes
        check("lean budget: the duty-holder's porch growth past"
              " 4h is the surfacing itself (actionable entry +"
              " line segment + clause) — item 27 amends item 2's"
              " count-word-only bound for the holder; the"
              " non-holder's byte bound rides the probe",
              0 < delta < 300,
              f"delta={delta} ({fresh_bytes}->{aged_bytes})")
        st, body, _ = porch(quinn_tok)
        check("item2: pick owed >4h surfaces on the LOSER's porch",
              st == 200 and body.get("picks_owed", 0) >= 1
              and "owed >4h" in body.get("line", ""))
        check("item27: the non-holder keeps the count with NO"
              " actionable (item 2's bilateral design unchanged)",
              body.get("picks_owed") == 1
              and not any(e.get("kind") in ("pick_to_choose",
                                            "pick_to_declare")
                          for e in body.get("actionable", [])),
              f"body={body}")
    else:
        check("item2: aged-pick checks skipped — no LT_REHEARSAL_DB"
              " file DB (zero case asserted above)", True)
    st, body = lean_pick(pia_tok, "pick_waive", aged_pid)
    check("item14: the aged pick waives lean, clearing the gate",
          st == 200 and body["pick"]["status"] == "waived")

    # ================= item 14: declare / veto branches =============
    decisive(sana, tomas, tomas_id)
    sp = get_picks(sana_tok)
    spid = sp[0]["pick_id"] if sp else -1
    st, body = lean_pick(sana_tok, "pick_choose", spid,
                         {"privilege": "game"})
    check("item14: winner chooses the game privilege lean",
          st == 200 and body["pick"]["status"]
          == "awaiting_loser_declaration")
    # Item 27, the unaged negative for the declare duty (asserts
    # on every backend): the pick sits in
    # awaiting_loser_declaration but is minutes old — the 4h
    # gate binds, so the loser's porch counts nothing and names
    # no duty yet.
    st, tbody, _ = porch(tomas_tok)
    check("item27: unaged declaration pick — the loser's porch"
          " counts nothing and names no duty",
          st == 200 and tbody.get("picks_owed") == 0
          and not any(e.get("kind") == "pick_to_declare"
                      for e in tbody.get("actionable", [])),
          f"body={tbody}")
    if DB_PATH and os.path.exists(DB_PATH):
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE pick_rights SET created_at=%s WHERE id=%s"
                     .replace("%s", "?"),
                     ("2020-01-01T00:00:00+00:00", spid))
        conn.commit()
        conn.close()
        st, tbody, _ = porch(tomas_tok)
        declare = [e for e in tbody.get("actionable", [])
                   if e.get("kind") == "pick_to_declare"]
        check("item27: aged awaiting_loser_declaration names"
              " the LOSER's duty — pick_to_declare, pick and"
              " pairing named, waiting_on_you counts it",
              st == 200 and tbody.get("picks_owed", 0) >= 1
              and len(declare) == 1
              and declare[0].get("pick_id") == spid
              and declare[0].get("opponent") == SANA
              and declare[0].get("winner") == SANA
              and tbody.get("waiting_on_you", 0) >= 1
              and f"Pick {spid} vs {SANA} — name the winner's"
              " first move" in tbody.get("line", "")
              and "owed >4h" in tbody.get("line", ""),
              f"declare={declare}")
        st, sbody, _ = porch(sana_tok)
        check("item27: the declaration's non-holder (the winner)"
              " keeps the count with NO actionable",
              st == 200 and sbody.get("picks_owed") == 1
              and "owed >4h" in sbody.get("line", "")
              and not any(e.get("kind") in ("pick_to_choose",
                                            "pick_to_declare")
                          for e in sbody.get("actionable", [])),
              f"body={sbody}")
    else:
        check("item27: aged declaration checks skipped — no"
              " LT_REHEARSAL_DB file DB (unaged case asserted"
              " above)", True)
    st, _ = lean_pick(sana_tok, "pick_declare", spid, {"move": "d4"})
    check("item14: winner cannot declare (400, web rule)", st == 400)
    st, body = lean_pick(tomas_tok, "pick_declare", spid,
                         {"move": "d4"})
    check("item14: loser declares the winner's first move lean",
          st == 200 and body["pick"]["status"] == "awaiting_game"
          and body["pick"]["declared_move"] == "d4"
          and body["pick"]["designated_creator_id"] == sana_id)
    # Item 26, the other creator shape: the WINNER is designated
    # creator here (game privilege + declare). Sana's porch shows
    # the duty; Tomas's shows neither the entry nor the count.
    st, sbody, _ = porch(sana_tok)
    sduty = [e for e in sbody.get("actionable", [])
             if e.get("kind") == "pick_to_open"]
    check("item26: a winner who is designated creator sees the"
          " duty on her own porch",
          st == 200 and sbody.get("picks_owed", 0) >= 1
          and len(sduty) == 1 and sduty[0].get("pick_id") == spid
          and sduty[0].get("opponent") == TOMAS,
          f"duty={sduty}")
    check("item27: winner-creator's duty-only line carries no"
          " '>4h' either",
          "owed >4h" not in sbody.get("line", ""),
          f"line={sbody.get('line')}")
    st, tbody, _ = porch(tomas_tok)
    check("item26: the other side of that pairing sees no duty"
          " and no count",
          st == 200 and tbody.get("picks_owed") == 0
          and not any(e.get("kind") == "pick_to_open"
                      for e in tbody.get("actionable", [])))
    # Item 27, the mixed porch: Sana holds the settled creator
    # duty (spid, above). Give her an AGED unsettled pick in a
    # SECOND pairing — Pia beats her and banks a pick, backdated
    # so it ages unsettled with Pia holding its duty. (The two
    # components must come from different pairings: a new game
    # in a pairing supersedes — waives — its unsettled pick, so
    # one pairing can never hold both at once.) Sana's porch:
    # picks_owed is the TOTAL (2), the '>4h' clause counts the
    # unsettled component only (1), her creator duty is named,
    # and Pia's duty in the other pairing names nothing for her.
    if DB_PATH and os.path.exists(DB_PATH):
        g_mix = decisive(pia, sana, sana_id)
        pp = get_picks(pia_tok)
        mix = [p for p in pp
               if p.get("source_game_id") == g_mix]
        mpid = mix[0]["pick_id"] if mix else -1
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE pick_rights SET created_at=%s WHERE id=%s"
                     .replace("%s", "?"),
                     ("2020-01-01T00:00:00+00:00", mpid))
        conn.commit()
        conn.close()
        st, sbody, _ = porch(sana_tok)
        kinds = [e.get("kind") for e in sbody.get("actionable", [])]
        check("item27: mixed porch — picks_owed is the total (2),"
              " the '>4h' clause counts the unsettled one only,"
              " the creator duty is named and the other pairing's"
              " duty is not",
              st == 200 and sbody.get("picks_owed") == 2
              and "and 1 pick owed >4h" in sbody.get("line", "")
              and "pick_to_open" in kinds
              and "pick_to_choose" not in kinds
              and "pick_to_declare" not in kinds,
              f"body={sbody}")
        st, body = lean_pick(pia_tok, "pick_waive", mpid)
        check("item27: mixed fixture cleanup — Pia waives her"
              " aged pick", st == 200
              and body["pick"]["status"] == "waived")
    else:
        check("item27: mixed-porch checks skipped — no"
              " LT_REHEARSAL_DB file DB", True)
    st, body = lean_pick(sana_tok, "pick_waive", spid)
    check("item14: winner waives a settled pick lean",
          st == 200 and body["pick"]["status"] == "waived")

    decisive(sana, tomas, tomas_id)
    sp = get_picks(sana_tok)
    spid = sp[0]["pick_id"] if sp else -1
    st, body = lean_pick(tomas_tok, "pick_veto", spid)
    check("item14: loser vetoes lean",
          st == 200 and body["pick"]["status"] == "vetoed"
          and body["pick"]["veto_left"] is False)
    decisive(sana, tomas, tomas_id)
    sp = get_picks(sana_tok)
    spid = sp[0]["pick_id"] if sp else -1
    st, _ = lean_pick(tomas_tok, "pick_veto", spid)
    check("item14: second veto in the season refused (400, web rule)",
          st == 400)
    st, body = lean_pick(sana_tok, "pick_choose", spid,
                         {"privilege": "game"})
    st2, body2 = lean_pick(tomas_tok, "pick_declare", spid, {})
    check("item14: empty declare waives the naming, winner to open",
          st == 200 and st2 == 200
          and body2["pick"]["status"] == "awaiting_game"
          and body2["pick"]["declared_move"] is None
          and body2["pick"]["designated_creator_id"] == sana_id)
    g_s = challenge(sana, tomas_id, "white")
    accept(tomas, g_s)
    act(tomas, g_s, "resign")
    sp = get_picks(sana_tok)
    if sp:
        lean_pick(sana_tok, "pick_waive", sp[0]["pick_id"])

    # ================= item 9: the WEB creation door ================
    tot_u_before, _ = ledger_points(uma, UMA)
    ex_web = web_exhibition_challenge(uma, vik_id)
    accept(vik, ex_web)
    act(vik, ex_web, "resign")
    ex_state, _ = state(uma_tok, ex_web)
    check("item9: web-created exhibition recorded + marked lean",
          ex_state.get("exhibition") is True
          and ex_state.get("result") == "1-0")
    check("item9: web exhibition banks no pick",
          get_picks(uma_tok) == [] and get_picks(vik_tok) == [])
    tot_u_after, _ = ledger_points(uma, UMA)
    check("item9: web exhibition moves no all-time standings",
          tot_u_before == tot_u_after,
          f"{tot_u_before}->{tot_u_after}")
    g_norm = decisive(uma, vik, vik_id)
    check("item9: the pairing's next season game banks its pick"
          " normally after an exhibition",
          len(get_picks(uma_tok)) == 1)
    up = get_picks(uma_tok)
    if up:
        lean_pick(uma_tok, "pick_waive", up[0]["pick_id"])

    # ================= item 11: draw claims lean ====================
    st, body = lean_challenge(wren_tok, zed_id)
    cg = body.get("game_id")
    lean_act(zed_tok, cg, "challenge_accept")
    c_state, c_bytes = state(wren_tok, cg)
    check("item11: state block carries claim flags, both false at"
          " the start", c_state.get("claim_fifty") is False
          and c_state.get("claim_threefold") is False)
    check("lean budget: claim flags ride a compact state block"
          " (<1500 bytes)", 0 < c_bytes < 1500, f"bytes={c_bytes}")
    st, _ = lean_act(wren_tok, cg, "claim_draw", {"kind": "threefold"})
    check("item11: a claim that does not hold is refused (409)",
          st == 409)
    ok = True
    for san, tok in [("Nf3", wren_tok), ("Nf6", zed_tok),
                     ("Ng1", wren_tok), ("Ng8", zed_tok),
                     ("Nf3", wren_tok), ("Nf6", zed_tok),
                     ("Ng1", wren_tok), ("Ng8", zed_tok)]:
        st, _ = lean_move(tok, cg, san)
        ok = ok and st == 200
    check("item11: knight shuffle played lean", ok)
    c_state, _ = state(wren_tok, cg)
    check("item11: state block flags the threefold claim for the"
          " player to move", c_state.get("claim_threefold") is True
          and c_state.get("claim_fifty") is False)
    st, _ = lean_act(zed_tok, cg, "claim_draw", {"kind": "threefold"})
    check("item11: claim by the player NOT to move refused (403)",
          st == 403)
    st, _ = lean_act(wren_tok, cg, "claim_draw", {"kind": "bogus"})
    check("item11: unknown claim kind refused (400)", st == 400)
    st, body = lean_act(wren_tok, cg, "claim_draw",
                        {"kind": "threefold"})
    check("item11: threefold claim lands lean — draw, claim reason",
          st == 200 and body.get("state", {}).get("result") == "1/2-1/2"
          and body.get("state", {}).get("end_reason")
          == "threefold repetition claim", f"body={body}")
    c_state, _ = state(wren_tok, cg)
    check("item11: claim flags clear once the game is finished",
          c_state.get("claim_threefold") is False
          and c_state.get("claim_fifty") is False)
    check("item11: a drawn game banks no pick",
          get_picks(wren_tok) == [] and get_picks(zed_tok) == [])

    st, body = lean_challenge(wren_tok, zed_id)
    fg = body.get("game_id")
    lean_act(zed_tok, fg, "challenge_accept")
    seq = fifty_move_sequence()
    ok = True
    for i, san in enumerate(seq):
        st, _ = lean_move(wren_tok if i % 2 == 0 else zed_tok, fg, san)
        if st != 200:
            ok = False
            break
    check("item11: fifty-move sequence played lean (112 plies)", ok,
          f"plies={len(seq)}")
    f_state, _ = state(wren_tok, fg)
    check("item11: state block flags the fifty-move claim",
          f_state.get("claim_fifty") is True)
    st, body = lean_act(wren_tok, fg, "claim_draw", {"kind": "fifty"})
    check("item11: fifty-move claim lands lean",
          st == 200 and body.get("state", {}).get("result") == "1/2-1/2"
          and body.get("state", {}).get("end_reason")
          == "fifty-move claim", f"st={st}")

    # ================= lean budget: the quiet porch =================
    st, body, rhea_bytes = porch(rhea_tok)
    check("lean budget: a quiet porch stays small (<800 bytes) and"
          " carries picks_owed 0",
          st == 200 and rhea_bytes < 800
          and body.get("picks_owed") == 0
          and body.get("waiting_on_you") == 0,
          f"bytes={rhea_bytes}")
    check("item26: a player with no creator duty has no"
          " pick_to_open actionable",
          not any(e.get("kind") == "pick_to_open"
                  for e in body.get("actionable", [])))
    check("item27: a player with no unsettled duty has no"
          " pick_to_choose / pick_to_declare actionable",
          not any(e.get("kind") in ("pick_to_choose",
                                    "pick_to_declare")
                  for e in body.get("actionable", [])))
    check("item14: a player with no picks reads an empty list lean",
          get_picks(rhea_tok) == [])

    print(f"\n{len(FAILURES)} failure(s)")
    for f in FAILURES:
        print("FAILED:", f)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
