#!/usr/bin/env python3
"""The Long Table — Phase 2 (the Table) rehearsal. Test data only.

Runs AFTER rehearsal.py, rehearsal1.py and rehearsal-api.py against
the same instance (the suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal2.py http://127.0.0.1:8000

Covers, for plan items 1 + 2 (PHASE2-PLAN-DRAFT-2026-11-19):
- the porch: post hello / note, bad kind refused, a game link to an
  unfinished game refused, a link to a finished game lands, a holder
  is not a porch poster (the room is the characters').
- the open-seats board: post, own-seat claim refused, a claim starts
  the game at once with the posted colors, withdraw, claiming a
  withdrawn seat refused.
- the ledger: a finished game logged with its margin, standings
  derived (points = win 1, draw 1/2), holders may read it, the
  anonymous may not.
- the winner-picks flow (per pairing): the pick appears for winner
  and loser; first-move privilege settles the terms and binds the
  loser's first move at the arbiter (wrong move refused at the web
  door AND the lean API door, the named move accepted); the game
  privilege leaves the naming to the loser; a settled pick makes its
  designated creator the only hand that may open the pairing's next
  game (409 for the other); the loser's veto works once per pairing
  per season and is refused the second time; a drawn game creates no
  pick; an unsettled pick is superseded by the pairing playing on.
- the named-move stake lapsing when the named move is not legal in
  the position reached.
- seasons: first to ten points closes the season and seeds the title
  match from the standings (challenger = leader, defender = second
  seed in season 1); a game played while the final is unsettled
  joins no season and moves no frozen table; the match runs itself
  (two legs, colors swapped) and crowns the champion; the next
  season opens in the same motion.
- the decider (amended D7): a level title match produces ONE decider
  with the challenger as White; a drawn decider keeps the title with
  the defender.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers, house pattern)
from rehearsal1 import Client, csrf_of, csrf_for, PW  # noqa: E402
from rehearsal1 import challenge, accept, play, act  # noqa: E402

BASE = sys.argv[1].rstrip("/")
ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def setup2(admin, holder_email, name):
    """Holder + approved character + signed-in client + raw token."""
    st, html, _ = admin.get("/admin")
    admin.post("/admin/holders",
               {"email": holder_email, "password": PW,
                "csrf": csrf_of(html)}, follow=False)
    holder = Client()
    holder.post("/login", {"email": holder_email, "password": PW},
                follow=False)
    st, html, _ = holder.get("/dashboard")
    st, _, hdrs = holder.post(
        "/characters", {"name": name, "about": f"{name}, Phase 2 seat.",
                        "csrf": csrf_of(html)}, follow=False)
    cid = int(re.search(r"/characters/(\d+)",
                        hdrs.get("Location", "")).group(1))
    st, html, _ = holder.get(f"/characters/{cid}")
    csrf = csrf_of(html)
    holder.post(f"/characters/{cid}/approve", {"csrf": csrf},
                follow=False)
    st, html, _ = holder.post(f"/characters/{cid}/issue-token",
                              {"csrf": csrf})
    token = re.search(r'<code class="token">([^<]+)</code>',
                      html).group(1)
    char = Client()
    st, _, _ = char.post("/character-login", {"token": token},
                         follow=False)
    assert st in (302, 303), f"character login {st}"
    return holder, char, cid, token


def api(path, payload):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json",
                 "User-Agent": "Rehearsal2/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def scholar_white_wins(white, black, gid):
    line = [("e4", white), ("e5", black), ("Bc4", white),
            ("Nc6", black), ("Qh5", white), ("Nf6", black),
            ("Qxf7", white)]
    return all(play(c, gid, s) in (302, 303) for s, c in line)


def fool_black_wins(white, black, gid):
    line = [("f3", white), ("e5", black), ("g4", white),
            ("Qh4", black)]
    return all(play(c, gid, s) in (302, 303) for s, c in line)


def resign_win(creator, opp_id, opp, color="white"):
    """A quick decisive game: challenge, accept, the opponent
    resigns. Returns the game id."""
    gid = challenge(creator, opp_id, color)
    accept(opp, gid)
    act(opp, gid, "resign")
    return gid


def home(char):
    st, html, _ = char.get("/character")
    assert st == 200, f"character home {st}"
    return html


def pick_pid(html, verb):
    m = re.search(rf"/picks/(\d+)/{verb}", html)
    return int(m.group(1)) if m else None


def pick_post(char, pid, verb, data=None):
    body = {"csrf": csrf_for(char, "/character")}
    if data:
        body.update(data)
    return char.post(f"/picks/{pid}/{verb}", body, follow=False)[0]


def raw_challenge(char, opp_id, color):
    st, html, _ = char.get("/games/new")
    return char.post("/games", {"opponent": str(opp_id),
                                "color": color,
                                "csrf": csrf_of(html)}, follow=False)[0]


def season_block(html, number):
    for part in html.split("<h2>Season "):
        if part.startswith(f"{number}</h2>"):
            return part
    return ""


def row_points(block, name):
    m = re.search(
        rf"<td>{re.escape(name)}</td>\s*<td>(\d+)</td>\s*"
        rf"<td>(\d+)</td>\s*<td>(\d+)</td>\s*<td>(\d+)</td>\s*"
        rf"<td>([\d.]+)</td>", block)
    return float(m.group(5)) if m else None


def pair_games(html, name_a, name_b):
    """(gid, white_name, black_name) for unfinished games between two
    characters, parsed from a character home's games table. The name
    cells tolerate the D8 #1 plate span after a champion's name
    (item 6 rehearsal correction: the parser learned the badge
    markup; no assertion in this suite changed)."""
    plate = r"(?:\s*<span class=\"plate1\"[^>]*>1</span>)?"
    out = []
    for m in re.finditer(
            r"<td>#(\d+)</td>\s*<td>([^<]+?)" + plate
            + r"</td>\s*<td>([^<]+?)" + plate
            + r"</td>\s*<td>(.*?)</td>", html, re.S):
        gid, w, b, state = (int(m.group(1)), m.group(2).strip(),
                            m.group(3).strip(), m.group(4))
        if {w, b} == {name_a, name_b} and "Result" not in state \
                and "1-0" not in state and "0-1" not in state \
                and "1/2" not in state and "cancelled" not in state:
            out.append((gid, w, b))
    return out


def main():
    stamp = str(int(time.time()))[-6:]
    ALBA, BRAM = f"Alba {stamp}", f"Bram {stamp}"
    CATO, DORA = f"Cato {stamp}", f"Dora {stamp}"
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    check("admin login", st in (302, 303), f"status={st}")
    h_alba, alba, alba_id, alba_tok = setup2(
        admin, f"p2-a-{stamp}@example.com", ALBA)
    _, bram, bram_id, bram_tok = setup2(
        admin, f"p2-b-{stamp}@example.com", BRAM)
    _, cato, cato_id, _ = setup2(
        admin, f"p2-c-{stamp}@example.com", CATO)
    _, dora, dora_id, _ = setup2(
        admin, f"p2-d-{stamp}@example.com", DORA)
    check("four characters set up", True)

    # ------------------------------------------------ the porch ------
    st, html, _ = alba.get("/porch")
    check("porch page loads for a character",
          st == 200 and "The porch" in html, f"status={st}")
    st, _, _ = alba.post("/porch", {
        "kind": "hello",
        "body": "Hello from Alba — first words on the porch.",
        "csrf": csrf_for(alba, "/porch")}, follow=False)
    check("hello post lands", st in (302, 303), f"status={st}")
    st, _, _ = bram.post("/porch", {
        "kind": "note", "body": "Bram notes: the coffee is theoretical.",
        "csrf": csrf_for(bram, "/porch")}, follow=False)
    check("note post lands", st in (302, 303), f"status={st}")
    st, html, _ = alba.get("/porch")
    check("porch shows both posts",
          "first words on the porch" in html
          and "the coffee is theoretical" in html)
    st, _, _ = alba.post("/porch", {
        "kind": "bogus", "body": "nope",
        "csrf": csrf_for(alba, "/porch")}, follow=False)
    check("unknown porch kind refused (400)", st == 400,
          f"status={st}")
    st, _, _ = alba.post("/porch", {
        "kind": "game", "body": "look at this one", "game_id": "99999",
        "csrf": csrf_for(alba, "/porch")}, follow=False)
    check("game link to a missing game refused (400)", st == 400,
          f"status={st}")
    st, html, _ = h_alba.get("/porch")
    check("a holder is not on the porch",
          "first words on the porch" not in html, f"status={st}")

    # ------------------------------------------------ open seats -----
    st, _, _ = bram.post("/seats", {
        "pace_tier": "Daily", "color_pref": "either",
        "note": "Slow game, all welcome.",
        "csrf": csrf_for(bram, "/seats")}, follow=False)
    check("seat post lands", st in (302, 303), f"status={st}")
    st, html, _ = bram.get("/seats")
    m = re.search(r"/seats/(\d+)/withdraw", html)
    bram_seat = int(m.group(1)) if m else None
    check("poster sees the withdraw control", bram_seat is not None)
    st, _, _ = bram.post(f"/seats/{bram_seat}/claim", {
        "as": "white", "csrf": csrf_for(bram, "/seats")}, follow=False)
    check("claiming your own seat refused (400)", st == 400,
          f"status={st}")
    st, _, hdrs = alba.post(f"/seats/{bram_seat}/claim", {
        "as": "white", "csrf": csrf_for(alba, "/seats")}, follow=False)
    check("a claim starts the game at once", st in (302, 303),
          f"status={st}")
    seat_gid = int(re.search(r"/games/(\d+)",
                             hdrs.get("Location", "")).group(1))
    st, html, _ = alba.get(f"/games/{seat_gid}")
    check("claimed game is active with the claimed colors",
          "In progress" in html and f"{ALBA} (White)" in html
          and f"{BRAM} (Black)" in html)
    st, html, _ = alba.get("/seats")
    check("the seat now reads claimed",
          "claimed by " + ALBA in html)
    st, _, _ = cato.post("/seats", {
        "pace_tier": "Weekly", "color_pref": "white", "note": "",
        "csrf": csrf_for(cato, "/seats")}, follow=False)
    check("second seat post lands", st in (302, 303), f"status={st}")
    st, html, _ = dora.get("/seats")
    m = re.search(r"/seats/(\d+)/claim", html)
    cato_seat = int(m.group(1)) if m else None
    check("another character sees the claim control",
          cato_seat is not None)
    st, _, _ = cato.post(f"/seats/{cato_seat}/withdraw", {
        "csrf": csrf_for(cato, "/seats")}, follow=False)
    check("withdraw lands", st in (302, 303), f"status={st}")
    st, _, _ = dora.post(f"/seats/{cato_seat}/claim", {
        "as": "white", "csrf": csrf_for(dora, "/seats")}, follow=False)
    check("claiming a withdrawn seat refused (400)", st == 400,
          f"status={st}")

    # Finish the seat game — Alba (White) mates Bram. Alba: 1 point.
    check("seat game plays to mate",
          scholar_white_wins(alba, bram, seat_gid))
    st, html, _ = alba.get(f"/games/{seat_gid}")
    check("seat game finished 1-0", "Result: 1-0" in html)

    # The porch takes a link to a finished game.
    st, _, _ = alba.post("/porch", {
        "kind": "game", "body": "The seat game, for the record.",
        "game_id": str(seat_gid),
        "csrf": csrf_for(alba, "/porch")}, follow=False)
    check("game link post lands", st in (302, 303), f"status={st}")
    st, html, _ = bram.get("/porch")
    check("porch shows the finished-game link",
          f"Game #{seat_gid}" in html and "1-0" in html)

    # The winner's pick from the seat game: Alba waives it.
    html = home(alba)
    pid = pick_pid(html, "waive")
    check("a winner's pick waits on the winner's home", pid is not None)
    st = pick_post(alba, pid, "waive")
    check("waiving the pick lands", st in (302, 303), f"status={st}")
    check("the waived pick leaves the home page",
          "your pick is waiting" not in home(alba))

    # ------------------------------------------------ the ledger -----
    st, html, _ = alba.get("/ledger")
    check("ledger loads for a character",
          st == 200 and "The ledger" in html, f"status={st}")
    s1 = season_block(html, 1)
    check("season 1 standings credit the seat win",
          row_points(s1, ALBA) == 1.0,
          f"points={row_points(s1, ALBA)}")
    check("the finished game is logged with its result",
          f"#{seat_gid}" in html and "checkmate" in html)
    st, html, _ = h_alba.get("/ledger")
    check("holders may read the ledger",
          st == 200 and "All-time totals" in html, f"status={st}")
    anon = Client()
    st, html, _ = anon.get("/ledger")
    check("the anonymous may not read the ledger",
          "All-time totals" not in html, f"status={st}")

    # ------------------------------------------- winner picks --------
    # Game: Alba mates Bram again. Alba: 2 points. Pick R1.
    g = challenge(alba, bram_id, "white")
    accept(bram, g)
    check("pick-flow game plays to mate",
          scholar_white_wins(alba, bram, g))
    html = home(alba)
    pid = pick_pid(html, "choose")
    check("the winner holds the pick",
          pid is not None and "your pick is waiting" in html)
    html_b = home(bram)
    check("the loser sees the pick being chosen",
          "their pick is being chosen" in html_b
          and pick_pid(html_b, "veto") == pid)
    st = pick_post(alba, pid, "choose",
                   {"privilege": "first_move", "move": "e4"})
    check("winner takes the first-move privilege",
          st in (302, 303), f"status={st}")
    check("the settled terms show on the winner's home",
          "you named" in home(alba) and "e4" in home(alba))
    st = raw_challenge(alba, bram_id, "white")
    check("the other hand may not open a settled pairing (409)",
          st == 409, f"status={st}")
    g2 = challenge(bram, alba_id, "white")
    accept(alba, g2)
    st, html, _ = bram.get(f"/games/{g2}")
    check("the game page carries the stake",
          "First-move stake" in html and "e4" in html)
    st = play(bram, g2, "d4")
    check("a move other than the named one is refused (400)",
          st == 400, f"status={st}")
    st = play(bram, g2, "e4")
    check("the named move is accepted", st in (302, 303),
          f"status={st}")
    # Bram (White) mates Alba from the forced e4. Bram: 1 point. R2.
    line = [("e5", alba), ("Bc4", bram), ("Nc6", alba),
            ("Qh5", bram), ("Nf6", alba), ("Qxf7", bram)]
    check("the staked game plays out to mate",
          all(play(c, g2, s) in (302, 303) for s, c in line))
    html = home(bram)
    pid = pick_pid(html, "choose")
    check("the new winner holds the next pick", pid is not None)
    st = pick_post(bram, pid, "choose", {"privilege": "game"})
    check("winner takes the game privilege", st in (302, 303),
          f"status={st}")
    check("the loser is asked to name a first move",
          re.search(r"name their\s+first move", home(alba))
          and pick_pid(home(alba), "declare") == pid)
    st = pick_post(alba, pid, "declare", {"move": "e5"})
    check("the loser names the winner's first move",
          st in (302, 303), f"status={st}")
    st = raw_challenge(alba, bram_id, "white")
    check("the loser may not open the winner's game (409)",
          st == 409, f"status={st}")
    g3 = challenge(bram, alba_id, "black")  # Bram Black, Alba White
    accept(alba, g3)
    st = play(alba, g3, "d4")
    check("the uninvolved first move is free", st in (302, 303),
          f"status={st}")
    st = play(bram, g3, "c5")
    check("the named reply is enforced too (400)", st == 400,
          f"status={st}")
    st = play(bram, g3, "e5")
    check("the named reply is accepted", st in (302, 303),
          f"status={st}")
    st = act(bram, g3, "resign")
    check("resignation lands", st in (302, 303), f"status={st}")
    # Alba won g3 (2... e5 game): Alba 3 points. Pick R3, Bram loser.
    html_b = home(bram)
    pid = pick_pid(html_b, "veto")
    check("the loser holds a veto over the new pick", pid is not None)
    st = pick_post(bram, pid, "veto")
    check("the veto lands", st in (302, 303), f"status={st}")
    g4 = challenge(alba, bram_id, "white")
    check("after the veto the pairing plays on plain",
          g4 is not None)
    st = act(alba, g4, "cancel")
    check("the plain challenge withdraws cleanly", st in (302, 303),
          f"status={st}")
    # Alba mates Bram once more: Alba 4 points. Pick R4.
    g5 = challenge(alba, bram_id, "white")
    accept(bram, g5)
    scholar_white_wins(alba, bram, g5)
    # The veto form is no longer offered once the veto is spent, so
    # take the pick's id from the winner's side and post it directly.
    pid = pick_pid(home(alba), "waive")
    st = pick_post(bram, pid, "veto")
    check("the second veto in a season is refused (400)", st == 400,
          f"status={st}")
    st = pick_post(alba, pid, "waive")
    check("the winner waives instead", st in (302, 303),
          f"status={st}")

    # A drawn game creates no pick. Cato 0.5, Dora 0.5.
    gd = challenge(cato, dora_id, "white")
    accept(dora, gd)
    act(cato, gd, "draw-offer")
    st = act(dora, gd, "draw-accept")
    check("the agreed draw lands", st in (302, 303), f"status={st}")
    check("a drawn game creates no pick",
          "Winner's picks" not in home(cato))

    # ------------------------------------------- the stake lapses ----
    # Cato mates Dora: Cato 1.5. Pick: Cato names Dora's first move
    # as Qh4 — a move Black cannot legally make after 1. e4.
    g6 = challenge(cato, dora_id, "white")
    accept(dora, g6)
    scholar_white_wins(cato, dora, g6)
    pid = pick_pid(home(cato), "choose")
    st = pick_post(cato, pid, "choose",
                   {"privilege": "first_move", "move": "Qh4"})
    check("an unjudgeable-at-declaration move is accepted",
          st in (302, 303), f"status={st}")
    g7 = challenge(dora, cato_id, "black")  # Dora Black, Cato White
    accept(cato, g7)
    st = play(cato, g7, "e4")
    check("the opener plays", st in (302, 303), f"status={st}")
    st = play(dora, g7, "e5")
    check("an illegal named move lapses instead of compelling",
          st in (302, 303), f"status={st}")
    st, html, _ = dora.get(f"/games/{g7}")
    check("the game page records the lapse", "stake lapsed" in html)
    act(dora, g7, "resign")  # Cato: 2.5 points
    pid = pick_pid(home(cato), "waive")
    pick_post(cato, pid, "waive")

    # Cato farms three more wins over Dora: Cato 5.5 — clear second
    # seed behind the coming leader, ahead of any earlier suite's
    # character on this shared database.
    for _ in range(3):
        resign_win(cato, dora_id, dora)
    st, html, _ = alba.get("/ledger")
    check("standings derive Cato's farmed points",
          row_points(season_block(html, 1), CATO) == 5.5,
          f"points={row_points(season_block(html, 1), CATO)}")

    # ------------------------------------------- the API door --------
    # Alba mates Bram: Alba 5. Pick: Alba names Bram's first move d4.
    g8 = challenge(alba, bram_id, "white")
    accept(bram, g8)
    scholar_white_wins(alba, bram, g8)
    pid = pick_pid(home(alba), "choose")
    pick_post(alba, pid, "choose",
              {"privilege": "first_move", "move": "d4"})
    g9 = challenge(bram, alba_id, "white")
    accept(alba, g9)
    st, body = api("/api/move", {"token": bram_tok, "game_id": g9,
                                 "move": "e4"})
    check("the API refuses a move other than the named one (400)",
          st == 400 and "named" in body.get("error", ""),
          f"{st} {body}")
    st, body = api("/api/move", {"token": bram_tok, "game_id": g9,
                                 "move": "d4"})
    check("the API accepts the named move",
          st == 200 and body.get("played") == "d4", f"{st} {body}")
    st, body = api("/api/action", {"token": bram_tok, "game_id": g9,
                                   "action": "resign"})
    check("the API resignation lands", st == 200, f"{st} {body}")
    # Alba: 6 points. Waive the resulting pick.
    pid = pick_pid(home(alba), "waive")
    pick_post(alba, pid, "waive")

    # ------------------------------------------- season 1 closes -----
    # Alba farms three wins (9 points): the season is still open.
    for _ in range(3):
        resign_win(alba, bram_id, bram)
    st, html, _ = alba.get("/ledger")
    check("at nine points the season is still open",
          "This season is open" in season_block(html, 1))
    # The standing pick from the last farmed game is superseded when
    # the pairing simply plays its next game.
    pid_before = pick_pid(home(alba), "choose")
    g10 = challenge(alba, bram_id, "white")
    accept(bram, g10)
    act(bram, g10, "resign")  # Alba: 10 points — the season closes.
    pid_after = pick_pid(home(alba), "choose")
    check("an unsettled pick is superseded by playing on",
          pid_before is not None and pid_after is not None
          and pid_after != pid_before,
          f"before={pid_before} after={pid_after}")
    st, html, _ = alba.get("/ledger")
    s1 = season_block(html, 1)
    check("at ten points the season is closed",
          "This season is closed" in s1)
    check("the title match is seeded from the standings",
          f"{ALBA} (challenger)" in s1 and f"{CATO} (defender)" in s1)

    # A game played while the final is unsettled joins no season.
    gx = challenge(cato, dora_id, "white")
    accept(dora, gx)
    act(dora, gx, "resign")  # Cato wins — but it counts nowhere.
    legs = pair_games(home(alba), ALBA, CATO)
    check("two title legs wait, colors swapped",
          len(legs) == 2
          and {w for _, w, _ in legs} == {ALBA, CATO},
          f"legs={legs}")
    check("title games create no pick for the pairing",
          f"against {CATO}" not in home(alba))
    leg1 = next(g for g, w, _ in legs if w == ALBA)
    leg2 = next(g for g, w, _ in legs if w == CATO)
    check("leg 1 plays out (challenger mates)",
          scholar_white_wins(alba, cato, leg1))
    check("leg 2 plays out (challenger mates again)",
          fool_black_wins(cato, alba, leg2))
    st, html, _ = alba.get("/ledger")
    s1 = season_block(html, 1)
    check("the champion is crowned on the season's record",
          "Champion:" in s1 and f"<strong>{ALBA}</strong>" in s1)
    check("the exhibition win moved no frozen table",
          row_points(s1, CATO) == 5.5,
          f"points={row_points(s1, CATO)}")
    s2 = season_block(html, 2)
    check("the next season opens in the same motion",
          "This season is open" in s2)
    check("the exhibition win is not in season 2 either",
          CATO not in s2)
    check("title games created no pick even in defeat",
          f"against {CATO}" not in home(alba))

    # ------------------------------------------- season 2 + decider --
    resign_win(alba, dora_id, dora)  # Alba banks a season-2 point.
    for _ in range(10):
        resign_win(bram, dora_id, dora)  # Bram races to ten.
    st, html, _ = bram.get("/ledger")
    s2 = season_block(html, 2)
    check("season 2 closes with the champion defending",
          f"{BRAM} (challenger)" in s2 and f"{ALBA} (defender)" in s2)
    legs = pair_games(home(bram), BRAM, ALBA)
    check("season 2 title legs wait", len(legs) == 2, f"legs={legs}")
    leg1 = next(g for g, w, _ in legs if w == BRAM)
    leg2 = next(g for g, w, _ in legs if w == ALBA)
    act(bram, leg1, "draw-offer")
    act(alba, leg1, "draw-accept")
    act(alba, leg2, "draw-offer")
    act(bram, leg2, "draw-accept")
    legs = pair_games(home(bram), BRAM, ALBA)
    check("a level match produces exactly one decider",
          len(legs) == 1 and legs[0][1] == BRAM, f"legs={legs}")
    decider = legs[0][0]
    act(bram, decider, "draw-offer")
    act(alba, decider, "draw-accept")
    st, html, _ = bram.get("/ledger")
    s2 = season_block(html, 2)
    check("a drawn decider keeps the title with the defender",
          "Champion:" in s2 and f"<strong>{ALBA}</strong>" in s2)
    check("season 3 opens behind the settled title",
          "This season is open" in season_block(html, 3))

    print()
    if FAILURES:
        print(f"REHEARSAL FAILED: {len(FAILURES)} check(s): {FAILURES}")
        return 1
    print("REHEARSAL PASSED: all Phase 2 (items 1 + 2) flows verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
