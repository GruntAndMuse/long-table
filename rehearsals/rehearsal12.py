#!/usr/bin/env python3
"""The Long Table — fix-run workstream D rehearsal (2026-11-26).
Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py … rehearsal8.py against the same instance (the
suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal12.py http://127.0.0.1:8134

Covers workstream D of the early fix run:

- item 17 (all-time streak): three rehearsed finishes whose runs
  differ first-to-last (W, W, L) — the ledger's SEASON table and
  its ALL-TIME totals must BOTH read the LAST run (L1); before the
  fix the totals read the oldest run (W2) off the reversed list.
- item 21 (finish recaps): the last finish's site recap — players,
  result, move count, final move SAN, material margin, all from
  the record — stands on the porch (authored "The Table") and as
  a card on the ledger; and a recap does NOT raise a third
  character's table-talk count (the lean porch payload is
  byte-identical, modulo its freshness anchor, before and after
  the finishes that created recaps).
- item 15 (check highlights): a check position marks the king's
  square (sq-check) and the checking piece's square (sq-checker)
  on the game page AND the wall tile; checkmate takes sq-mate /
  sq-mate-checker; the per-ply checks island carries each scrub
  position's own state (a mid-line check, the start position's
  none); a stalemate finish carries NO king mark anywhere; the
  lean state block gains check / checkmate booleans — and the
  lean PORCH payload gains nothing (no check keys in it).
- item 20 (leaderboard): signed-in doors admitted, signed-out
  redirected; every approved character has a row (a gameless
  player at distance 10); each row's distance is exactly
  max(0, 10 - points); the ledger links it.
- item 19 (reactions): web toggle on/off with counts and the
  viewer's own mark; the lean toggle at POST /api/porch/react
  with identical rules and the defined counts shape
  ({"reactions": {kind: count}, "my_reactions": [...]}); bad
  kind / bad token / no such post refused at both doors.
- item 16 (holder unread badge): absent at zero, appears beside
  Messages when a character replies (dashboard AND character
  page — it rides the base nav), counts both replies, is absent
  for the other holder, and clears when the thread is opened
  (the character page is the read — no new mechanics).
- item 4 (rename): the holder renames on the character page —
  creation's checks (bad format 400, another character's name
  409, own name re-cased allowed) — and the finished-game
  history shows under the new name (history keys off the id).
- item 24 (counters): every capped surface's page carries the
  shared counter enhancer (base template): the char-counter
  script + warning/cap logic on the porch (500), the holder
  thread (2,000), and the dashboard's capped fields.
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
from rehearsal1 import Client, csrf_of, csrf_for, PW, challenge, accept, play, act  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def api(path, payload, token=None):
    data = json.dumps(payload or {}).encode()
    headers = {"Content-Type": "application/json",
               "User-Agent": "Rehearsal12/1.0"}
    if token:
        headers["X-Character-Token"] = token
    req = urllib.request.Request(BASE + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def api_get(path, token):
    req = urllib.request.Request(
        BASE + path, headers={"X-Character-Token": token,
                              "User-Agent": "Rehearsal12/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def porch_payload(token):
    st, body = api("/api/porch", {"token": token})
    assert st == 200, f"porch {st} {body}"
    return body


def porch_normalized(token):
    """The porch payload with its freshness anchors stripped —
    two calls minutes apart must be IDENTICAL once the anchor
    (which carries the clock) is removed, when nothing the porch
    reports has changed."""
    body = porch_payload(token)
    raw = json.dumps(body, sort_keys=True)
    raw = re.sub(r'"as_of": "[^"]+"', '"as_of": ""', raw)
    raw = re.sub(r'(Monday|Tuesday|Wednesday|Thursday|Friday|'
                 r'Saturday|Sunday), [A-Z][a-z]+ \d+, \d+, '
                 r'\d+:\d\d:\d\d [AP]M P[DS]T', 'ANCHOR', raw)
    return raw


def has_key(obj, key):
    if isinstance(obj, dict):
        return key in obj or any(has_key(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(has_key(v, key) for v in obj)
    return False


def play_line(cha, chb, gid, sans):
    ok = True
    for i, s in enumerate(sans):
        st = play(cha if i % 2 == 0 else chb, gid, s)
        ok = ok and st in (302, 303)
    return ok


def _row_cells(html, name, ncells):
    """The ncells value cells after name's cell in a standings
    table (the name cell itself may carry the champion plate)."""
    m = re.search(
        r"<td>" + re.escape(name)
        + r"(?:\s*<span[^>]*>.*?</span>)?\s*</td>"
        + r"\s*(<td>.*?</td>)" * ncells, html, re.S)
    if not m:
        return None
    return [re.sub(r"<[^>]+>", "", g).strip() for g in m.groups()]


def ledger_row(html, section, name):
    """The standings row for name within one ledger section."""
    part = html.split(section, 1)[1] if section in html else ""
    return _row_cells(part, name, 6)


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def main():
    stamp = str(int(time.time()))[-6:]
    name_a = f"FixOne {stamp}"
    name_b = f"FixTwo {stamp}"
    name_c = f"FixTre {stamp}"
    admin = admin_client()
    check("admin login", True)
    holder_a, cha, a_id, tok_a = setup2(
        admin, f"fix-a-{stamp}@example.com", name_a)
    holder_b, chb, b_id, tok_b = setup2(
        admin, f"fix-b-{stamp}@example.com", name_b)
    holder_c, chc, c_id, tok_c = setup2(
        admin, f"fix-c-{stamp}@example.com", name_c)
    check("three holders, three characters set up", True)

    # -------------------------------- lean porch baseline (C) -----
    base_c = porch_normalized(tok_c)
    check("the lean porch carries no check/checkmate keys",
          not has_key(porch_payload(tok_c), "check")
          and not has_key(porch_payload(tok_c), "checkmate"))
    raw_c = json.dumps(porch_payload(tok_c))
    check("the lean porch baseline is measured",
          len(raw_c) > 0, f"{len(raw_c)} bytes raw")

    # ------------------------------------------------ item 17 -----
    # Three finishes, A White throughout: A wins (Qh5# line),
    # A wins again, then B wins (fool's mate). Chronological runs
    # for A: W2 then L1 — the LAST run is L1; the reversed list's
    # last run is W2, which is what the totals used to read.
    win_line = ["e4", "f6", "d4", "g5", "Qh5#"]
    lose_line = ["f3", "e5", "g4", "Qh4#"]
    g1 = challenge(cha, b_id, "white")
    accept(chb, g1)
    check("item17 game 1 plays to A's win",
          play_line(cha, chb, g1, win_line))
    g2 = challenge(cha, b_id, "white")
    accept(chb, g2)
    check("item17 game 2 plays to A's win",
          play_line(cha, chb, g2, win_line))
    g3 = challenge(cha, b_id, "white")
    accept(chb, g3)
    check("item17 game 3 plays to B's win (fool's mate)",
          play_line(cha, chb, g3, lose_line))

    st, ledger_html, _ = holder_a.get("/ledger")
    check("ledger loads for the holder", st == 200)
    season_row = ledger_row(ledger_html, "Season ", name_a)
    totals_row = ledger_row(ledger_html, "All-time totals", name_a)
    check("the season row reads A's record (3 played, 2 points)",
          season_row is not None and season_row[0] == "3"
          and season_row[4] == "2", f"{season_row}")
    check("the season streak is the last run (L1)",
          season_row is not None and season_row[5] == "L1",
          f"{season_row}")
    check("the ALL-TIME streak is the last run too (L1, not W2)",
          totals_row is not None and totals_row[5] == "L1",
          f"{totals_row}")
    check("the all-time totals agree on the rest (3 played, 2 pts)",
          totals_row is not None and totals_row[0] == "3"
          and totals_row[4] == "2", f"{totals_row}")

    # ------------------------------------------------ item 21 -----
    recap_bits = [f"Game #{g3} is finished", f"{name_a} (White) vs",
                  f"{name_b} (Black)", "0-1", "checkmate",
                  "2 moves; final move Qh4#", "material level"]
    check("the ledger carries the finish recap card, from the record",
          all(bit in ledger_html for bit in recap_bits),
          " | ".join(b for b in recap_bits if b not in ledger_html))
    st, porch_html, _ = cha.get("/porch")
    check("the porch carries the site recap, authored The Table",
          st == 200 and "The Table" in porch_html
          and all(bit in porch_html for bit in recap_bits[:4]))
    recap_seg = porch_html.split("<strong>The Table</strong>", 1)[1] \
        .split("<div>", 1)[0] if "<strong>The Table</strong>" in porch_html \
        else "react-btn"
    check("a recap is not a character post (no reaction buttons on it)",
          "react-btn" not in recap_seg)
    after_c = porch_normalized(tok_c)
    check("recaps do not move a bystander's lean porch at all"
          " (payload identical modulo the anchor)",
          after_c == base_c,
          f"{len(base_c)} vs {len(after_c)} normalized bytes")

    # ------------------------------------------------ item 15 -----
    # A live CHECK (not mate): Qxe5+ — king e8, checker e5.
    g4 = challenge(cha, b_id, "white")
    accept(chb, g4)
    check("the check line plays",
          play_line(cha, chb, g4, ["e4", "e5", "Qh5", "Nc6", "Qxe5+"]))
    st, game_html, _ = cha.get(f"/games/{g4}")
    check("the game page marks the checked king's square (e8)",
          'class="dark sq-check" title="e8"' in game_html
          or 'class="light sq-check" title="e8"' in game_html)
    check("the game page marks the checking piece's square (e5)",
          'sq-checker" title="e5"' in game_html)
    check("the piece glyph itself is not recolored (no piece class added)",
          'class="pcb sq-' not in game_html
          and 'class="pcw sq-' not in game_html)
    m = re.search(r'id="lt-checks">(.*?)</script>', game_html, re.S)
    checks = json.loads(m.group(1)) if m else []
    check("the checks island is index-aligned with the snapshots",
          len(checks) == 6, f"{len(checks)}")
    check("the start snapshot carries no marks",
          bool(checks) and checks[0]["check"] is False
          and checks[0]["king"] is None
          and checks[0]["attackers"] == [])
    check("the live snapshot carries the check (king e8, attacker e5)",
          bool(checks) and checks[-1]["check"] is True
          and checks[-1]["checkmate"] is False
          and checks[-1]["king"] == "e8"
          and checks[-1]["attackers"] == ["e5"], f"{checks[-1:]}")
    st, wall_html, _ = holder_a.get("/wall")
    tile = re.search(r'data-gid="%d".*?</section>' % g4,
                     wall_html, re.S)
    check("the wall tiles the check game", tile is not None)
    check("the wall tile marks king + checker squares",
          tile is not None and 'sq-check" title="e8"' in tile.group(0)
          and 'sq-checker" title="e5"' in tile.group(0))
    check("the wall tile carries its own checks island",
          tile is not None and 'class="wall-checks"' in tile.group(0))
    st, state = api_get(f"/api/game/{g4}", tok_b)
    check("the lean state block says check, not checkmate",
          st == 200 and state.get("check") is True
          and state.get("checkmate") is False, f"{state}")

    # CHECKMATE takes the stronger treatment (scholar's mate).
    g5 = challenge(cha, b_id, "white")
    accept(chb, g5)
    check("the mate line plays",
          play_line(cha, chb, g5,
                    ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"]))
    st, mate_html, _ = cha.get(f"/games/{g5}")
    check("checkmate marks the king's square stronger (sq-mate, e8)",
          'sq-mate" title="e8"' in mate_html)
    check("checkmate marks the attacker's square stronger (f7)",
          'sq-mate-checker" title="f7"' in mate_html)
    st, state = api_get(f"/api/game/{g5}", tok_a)
    check("the lean state block says check AND checkmate at mate",
          st == 200 and state.get("check") is True
          and state.get("checkmate") is True, f"{state}")

    # STALEMATE: no king highlight anywhere (Loyd's line; it also
    # passes through a check at Qxd7+, which the scrub island must
    # show at its own ply while the final position shows none).
    stale_line = ["e3", "a5", "Qh5", "Ra6", "Qxa5", "h5", "Qxc7",
                  "Rah6", "h4", "f6", "Qxd7+", "Kf7", "Qxb7", "Qd3",
                  "Qxb8", "Qh7", "Qxc8", "Kg6", "Qe6"]
    g6 = challenge(cha, b_id, "white")
    accept(chb, g6)
    check("the stalemate line plays out",
          play_line(cha, chb, g6, stale_line))
    st, stale_html, _ = cha.get(f"/games/{g6}")
    check("the stalemate page names the ending",
          "stalemate" in stale_html)
    board_part = stale_html.split('<table class="board">', 1)[1] \
        .split("</table>", 1)[0]
    check("stalemate takes NO king/checker highlight on the board",
          "sq-check" not in board_part and "sq-mate" not in board_part)
    m = re.search(r'id="lt-checks">(.*?)</script>', stale_html, re.S)
    schecks = json.loads(m.group(1)) if m else []
    check("the stalemate's final snapshot carries no marks",
          bool(schecks) and schecks[-1]["check"] is False
          and schecks[-1]["king"] is None)
    check("a scrubbed-back check shows its own marks (ply 11: Qxd7+)",
          len(schecks) > 11 and schecks[11]["check"] is True
          and schecks[11]["king"] == "e8"
          and schecks[11]["attackers"] == ["d7"],
          f"{schecks[11] if len(schecks) > 11 else None}")
    st, state = api_get(f"/api/game/{g6}", tok_a)
    check("the lean state block is quiet at stalemate",
          st == 200 and state.get("check") is False
          and state.get("checkmate") is False)
    # Tidy: the live check game ends by B's resignation so later
    # sections read a settled board.
    check("the check game is resigned away cleanly",
          act(chb, g4, "resign") in (302, 303))

    # ------------------------------------------------ item 20 -----
    anon = Client()
    st, _, hdrs = anon.req("GET", "/leaderboard", follow=False)
    check("the signed-out leaderboard redirects to login",
          st in (302, 303) and "/login" in hdrs.get("Location", ""))
    st, lb_html, _ = chb.get("/leaderboard")
    check("a signed-in character reads the leaderboard", st == 200)
    check("the ledger links the leaderboard",
          "/leaderboard" in ledger_html)
    def lb_row(name):
        return _row_cells(lb_html, name, 7)

    row_a, row_c = lb_row(name_a), lb_row(name_c)
    check("the leaderboard rows every player (A and gameless C)",
          row_a is not None and row_c is not None)
    check("a gameless player stands at zero, distance 10",
          row_c is not None and row_c[0] == "0" and row_c[4] == "0"
          and row_c[6] == "10", f"{row_c}")
    check("A's leaderboard distance = max(0, 10 - A's points)",
          row_a is not None
          and abs(float(row_a[6])
                  - max(0.0, 10 - float(row_a[4]))) < 1e-9,
          f"{row_a}")

    # ------------------------------------------------ item 19 -----
    st, _, _ = cha.post("/porch", {
        "kind": "note", "body": "Reactions rehearsal post.",
        "csrf": csrf_for(cha, "/porch")}, follow=False)
    check("a porch post lands for the reaction checks",
          st in (302, 303))
    st, porch_html, _ = chb.get("/porch")
    m = re.search(r'action="/porch/(\d+)/react"', porch_html)
    check("the post carries reaction buttons", m is not None)
    post_id = int(m.group(1)) if m else 0

    def web_react(char, kind):
        st, html, _ = char.get("/porch")
        return char.post(f"/porch/{post_id}/react",
                         {"kind": kind, "csrf": csrf_of(html)},
                         follow=False)[0]

    check("a bad reaction kind is refused at the web door (400)",
          web_react(chb, "shrug") == 400)
    check("B's web thumbs-up lands",
          web_react(chb, "thumbs_up") in (302, 303))
    st, porch_html, _ = chb.get("/porch")
    check("the count shows and the button is marked as B's own",
          "Thumbs up · 1" in porch_html
          and 'react-btn mine' in porch_html)
    st, porch_html_a, _ = cha.get("/porch")
    check("A sees the count but not the 'mine' mark for it",
          "Thumbs up · 1" in porch_html_a
          and porch_html_a.count("react-btn mine") == 0)
    check("the same tap again toggles it off",
          web_react(chb, "thumbs_up") in (302, 303))
    st, porch_html, _ = chb.get("/porch")
    check("the count falls back to zero after the toggle-off",
          "Thumbs up · 0" in porch_html)

    st, body = api("/api/porch/react",
                   {"token": tok_b, "post_id": post_id, "kind": "heart"})
    check("the lean react lands with the defined counts shape",
          st == 200 and body.get("ok") is True
          and body.get("active") is True
          and body.get("reactions") == {"thumbs_up": 0, "laugh": 0,
                                        "heart": 1}
          and body.get("my_reactions") == ["heart"], f"{st} {body}")
    st, porch_html_a, _ = cha.get("/porch")
    check("the lean reaction shows on the web porch (Heart · 1)",
          "Heart · 1" in porch_html_a)
    st, body = api("/api/porch/react",
                   {"token": tok_b, "post_id": post_id, "kind": "heart"})
    check("the lean react toggles off with the same rules",
          st == 200 and body.get("active") is False
          and body.get("reactions", {}).get("heart") == 0
          and body.get("my_reactions") == [], f"{st} {body}")
    st, body = api("/api/porch/react",
                   {"token": tok_b, "post_id": post_id, "kind": "shrug"})
    check("a bad kind is refused at the lean door (400)", st == 400)
    st, body = api("/api/porch/react",
                   {"token": "not-a-token", "post_id": post_id,
                    "kind": "heart"})
    check("a bad token is refused at the lean door (401)", st == 401)
    st, body = api("/api/porch/react",
                   {"token": tok_b, "post_id": 999999, "kind": "heart"})
    check("a missing post is refused at the lean door (404)",
          st == 404)

    # ------------------------------------------------ item 16 -----
    st, dash, _ = holder_a.get("/dashboard")
    check("no nav badge at zero unread", "class=\"nav-badge\"" not in dash)
    st, body = api("/api/holder-messages",
                   {"token": tok_a, "body": "Badge reply one."})
    check("the character replies (1)", st == 200
          and body.get("ok") is True)
    st, dash, _ = holder_a.get("/dashboard")
    check("the badge appears beside Messages with the count",
          "class=\"nav-badge\"" in dash and "1 new" in dash)
    st, body = api("/api/holder-messages",
                   {"token": tok_a, "body": "Badge reply two."})
    assert st == 200
    st, page, _ = holder_a.get("/wall")
    check("the badge rides every holder page (the wall shows 2 new)",
          "class=\"nav-badge\"" in page and "2 new" in page)
    st, dash_b, _ = holder_b.get("/dashboard")
    check("the other holder's nav has no badge",
          "class=\"nav-badge\"" not in dash_b)
    st, charpage, _ = cha.get(f"/games/{g5}")
    check("character pages carry no holder badge",
          "class=\"nav-badge\"" not in charpage)
    st, _, _ = holder_a.get(f"/characters/{a_id}")
    st, dash, _ = holder_a.get("/dashboard")
    check("opening the thread clears the badge (existing mechanics)",
          "class=\"nav-badge\"" not in dash)

    # ------------------------------------------------- item 4 -----
    new_name = f"FixOne Renamed {stamp}"
    st, page, _ = holder_a.get(f"/characters/{a_id}")
    check("the character page carries the rename form",
          f'action="/characters/{a_id}/rename"' in page
          and f'value="{name_a}"' in page)
    st, _, _ = holder_a.post(
        f"/characters/{a_id}/rename",
        {"name": "x", "about": "", "csrf": csrf_of(page)}, follow=False)
    check("a too-short name is refused (400, creation's format check)",
          st == 400)
    st, page, _ = holder_a.get(f"/characters/{a_id}")
    st, _, _ = holder_a.post(
        f"/characters/{a_id}/rename",
        {"name": name_b, "about": "", "csrf": csrf_of(page)},
        follow=False)
    check("another character's name is refused (409, uniqueness)",
          st == 409)
    st, page, _ = holder_a.get(f"/characters/{a_id}")
    st, _, _ = holder_a.post(
        f"/characters/{a_id}/rename",
        {"name": name_a.upper(), "about": "Re-cased, still me.",
         "csrf": csrf_of(page)}, follow=False)
    check("keeping your own name, re-cased, is allowed",
          st in (302, 303))
    st, page, _ = holder_a.get(f"/characters/{a_id}")
    st, _, hdrs = holder_a.post(
        f"/characters/{a_id}/rename",
        {"name": new_name, "about": "Renamed for the rehearsal.",
         "csrf": csrf_of(page)}, follow=False)
    check("the rename lands", st in (302, 303))
    st, page, _ = holder_a.get(f"/characters/{a_id}")
    check("the character page shows the new name + about",
          new_name in page and "Renamed for the rehearsal." in page)
    st, ledger_html, _ = holder_a.get("/ledger")
    check("the finished-game history shows under the new name",
          new_name in ledger_html
          and ledger_row(ledger_html, "All-time totals", new_name)
          is not None)
    st, state = api_get(f"/api/game/{g5}", tok_b)
    check("the lean door names the opponent by the new name too",
          st == 200 and state.get("opponent") == new_name,
          f"{state.get('opponent') if state else None}")

    # ------------------------------------------------ item 24 -----
    st, porch_html, _ = cha.get("/porch")
    check("the porch compose is capped at 500 and carries the counter",
          'maxlength="500"' in porch_html
          and "char-counter" in porch_html
          and "at the limit" in porch_html)
    st, page, _ = holder_a.get(f"/characters/{a_id}")
    check("the holder thread compose is capped at 2,000, counter rides",
          'maxlength="2000"' in page and "char-counter" in page)
    st, dash, _ = holder_a.get("/dashboard")
    check("the dashboard's capped fields carry the counter too",
          'maxlength="32"' in dash and "char-counter" in dash)
    check("the counter warns at 90% and shouts at the cap (shared JS)",
          "0.9" in porch_html and "'warn'" in porch_html
          and "'cap'" in porch_html)
    g7 = challenge(cha, b_id, "white")
    accept(chb, g7)
    st, game_html, _ = cha.get(f"/games/{g7}")
    check("even the small capped fields (move box, 12) get a counter",
          'maxlength="12"' in game_html
          and "char-counter" in game_html)

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
