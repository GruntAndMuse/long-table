#!/usr/bin/env python3
"""The Long Table — Phase 2 item 6 + D8 rehearsal. Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py and rehearsal3.py against the same instance (the
suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal4.py http://127.0.0.1:8123

Covers, for plan item 6 (DESIGN.md §11, piece sets) and D8 (the #1
plate):

- piece sets: classic is the default everywhere; a character picks
  the military set on its character page and the WHOLE board follows
  — squares, captured stacks, snapshot payload, and the reel's glyph
  map — in placeholder marks named by the joint-settled roles
  (Commander / Air Power / Artillery / Sniper / Special Forces /
  Infantry); the other player still sees classic (the choice is per
  viewer); a spectating holder's boards follow the HOLDER's pick,
  set on the dashboard; a bogus set is refused; switching back
  restores the glyphs exactly.
- the #1 plate: absent for the season's points leader before the
  title match settles (the plate attaches to the title match, never
  to points); present on the reigning champion's name on every
  name-read surface once a title match is won (character home,
  ledger standings + champion line + finished games, game headers,
  open-seats board); still on the champion while the next title
  match is undecided; transferred when that match is decided; and
  NEVER on the porch (page or porch-light payload).

Vacancy (no title match has ever been won, so the plate exists
nowhere) cannot be reached on the shared database — earlier suites
crown a champion. It is proven by a pre-pass against a FRESH empty
database, before the suite order runs:

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal4.py http://127.0.0.1:8124 --vacancy
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

VACANCY = "--vacancy" in sys.argv
BASE = sys.argv[1].rstrip("/")

sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers, house pattern)
from rehearsal1 import Client, csrf_of, csrf_for, PW  # noqa: E402
from rehearsal1 import challenge, accept, play, act  # noqa: E402
from rehearsal2 import setup2, resign_win, season_block  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []
PLATE = '<span class="plate1"'
GLYPH_CHARS = "♔♕♖♗♘♙♚♛♜♝♞♟"
MIL_TOKENS = ("CDR", "AIR", "ART", "SNP", "SF", "INF")


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def api(path, payload):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json",
                 "User-Agent": "Rehearsal4/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def home(char):
    st, html, _ = char.get("/character")
    assert st == 200, f"character home {st}"
    return html


def badged(name):
    """The plate markup as it renders right after a champion's name."""
    return f"{name} {PLATE}"


def pair_games4(html, name_a, name_b):
    """(gid, white_name, black_name) for unfinished games between two
    characters, parsed from a character home's games table — tolerant
    of the plate span after a champion's name."""
    out = []
    pat = (r"<td>#(\d+)</td>\s*<td>([^<]+?)(?:\s*" + re.escape(PLATE)
           + r"[^>]*>1</span>)?</td>\s*<td>([^<]+?)(?:\s*"
           + re.escape(PLATE) + r"[^>]*>1</span>)?</td>\s*<td>(.*?)</td>")
    for m in re.finditer(pat, html, re.S):
        gid, w, b, state = (int(m.group(1)), m.group(2).strip(),
                            m.group(3).strip(), m.group(4))
        if {w, b} == {name_a, name_b} and "1-0" not in state \
                and "0-1" not in state and "1/2" not in state \
                and "cancelled" not in state:
            out.append((gid, w, b))
    return out


def reigning_name(ledger_html):
    """The reigning champion's name, parsed from the ledger: seasons
    list newest first, so the first Champion line is the reign."""
    for part in ledger_html.split("<h2>Season ")[1:]:
        m = re.search(r"Champion:\s*<strong>([^<]+)</strong>", part)
        if m:
            return m.group(1)
    return None


def snapshots_of(html):
    m = re.search(r'id="lt-snapshots">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else []


def glyphmap_of(html):
    m = re.search(r'id="lt-glyphmap">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else {}


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


# ------------------------------------------------------------- vacancy --
def vacancy_main():
    stamp = str(int(time.time()))[-6:]
    UNO, DOS = f"Uno {stamp}", f"Dos {stamp}"
    admin = admin_client()
    check("admin login (vacancy)", True)
    _, uno, uno_id, uno_tok = setup2(
        admin, f"p2i6-v1-{stamp}@example.com", UNO)
    _, dos, dos_id, _ = setup2(
        admin, f"p2i6-v2-{stamp}@example.com", DOS)
    gid = challenge(uno, dos_id, "white")
    accept(dos, gid)
    play(uno, gid, "e4")
    st, html, _ = uno.get("/ledger")
    check("vacancy: the ledger names no champion",
          "Champion:" not in html)
    check("vacancy: no plate anywhere on the ledger", PLATE not in html)
    check("vacancy: no plate on the character home",
          PLATE not in home(uno))
    st, html, _ = uno.get(f"/games/{gid}")
    check("vacancy: no plate on the game header", PLATE not in html)
    st, html, _ = uno.get("/seats")
    check("vacancy: no plate on the seats board", PLATE not in html)
    st, html, _ = uno.get("/porch")
    check("vacancy: no plate on the porch", PLATE not in html)
    st, body = api("/api/porch", {"token": uno_tok})
    check("vacancy: no plate in the porch-light payload",
          st == 200 and "plate" not in body, f"{st}")
    print()
    if FAILURES:
        print(f"VACANCY FAILED: {len(FAILURES)}: {FAILURES}")
        return 1
    print("VACANCY PASSED: the plate exists nowhere while the title"
          " is vacant.")
    return 0


# ---------------------------------------------------------------- main --
def main():
    stamp = str(int(time.time()))[-6:]
    ELSA, FENN, GAIL = (f"Elsa {stamp}", f"Fenn {stamp}",
                        f"Gail {stamp}")
    admin = admin_client()
    check("admin login", True)
    h_elsa, elsa, elsa_id, elsa_tok = setup2(
        admin, f"p2i6-e-{stamp}@example.com", ELSA)
    _, fenn, fenn_id, _ = setup2(
        admin, f"p2i6-f-{stamp}@example.com", FENN)
    _, gail, gail_id, _ = setup2(
        admin, f"p2i6-g-{stamp}@example.com", GAIL)
    check("three characters set up", True)

    # The reigning champion from the earlier suites' title matches.
    st, ledger0, _ = elsa.get("/ledger")
    champ0 = reigning_name(ledger0)
    check("an earlier champion reigns when this suite opens",
          champ0 is not None, f"champ={champ0}")
    check("the reigning champion carries the plate on the ledger",
          badged(champ0) in ledger0)
    check("no plate beside any new character on the ledger",
          all(badged(n) not in ledger0 for n in (ELSA, FENN, GAIL)))

    # ------------------------------------------------ piece sets -----
    g_ps = challenge(elsa, gail_id, "white")
    accept(gail, g_ps)
    for c, s in ((elsa, "e4"), (gail, "d5"), (elsa, "exd5")):
        play(c, g_ps, s)
    st, html, _ = elsa.get(f"/games/{g_ps}")
    check("default board renders classic glyphs",
          "♟" in html and "CDR" not in html)
    check("the reel's glyph map is the classic set",
          glyphmap_of(html).get("K") == "♔")
    st, _, _ = elsa.post("/character/piece-set", {
        "set_id": "bogus", "csrf": csrf_for(elsa, "/character")},
        follow=False)
    check("a bogus piece set is refused (400)", st == 400,
          f"status={st}")
    st, _, _ = elsa.post("/character/piece-set", {
        "set_id": "military", "csrf": csrf_for(elsa, "/character")},
        follow=False)
    check("the military set pick lands", st in (302, 303),
          f"status={st}")
    st, html, _ = elsa.get(f"/games/{g_ps}")
    check("the board follows the pick — role marks, no glyphs",
          "CDR" in html and "INF" in html
          and not any(g in html for g in GLYPH_CHARS))
    check("white and black marks carry their colours",
          'class="pcw mil">CDR<' in html
          and 'class="pcb mil">INF<' in html)
    snaps = snapshots_of(html)
    check("the snapshot payload speaks the same set",
          snaps and snaps[-1]["taken_by_white"] == "INF",
          f"last={snaps[-1] if snaps else None}")
    check("the reel's glyph map follows the pick",
          glyphmap_of(html).get("K") == "CDR"
          and glyphmap_of(html).get("q") == "AIR")
    st, html, _ = gail.get(f"/games/{g_ps}")
    check("the other player still sees classic (per-viewer)",
          "♟" in html and "CDR" not in html)
    st, html, _ = h_elsa.get(f"/games/{g_ps}")
    check("a spectating holder starts on their own (classic) pick",
          "♟" in html and "CDR" not in html)
    st, _, _ = h_elsa.post("/holder/piece-set", {
        "set_id": "military", "csrf": csrf_for(h_elsa, "/dashboard")},
        follow=False)
    check("the holder's set pick lands", st in (302, 303),
          f"status={st}")
    st, html, _ = h_elsa.get(f"/games/{g_ps}")
    check("holder spectating follows the HOLDER's pick",
          "CDR" in html and not any(g in html for g in GLYPH_CHARS))
    st, _, _ = h_elsa.post("/holder/piece-set", {
        "set_id": "classic", "csrf": csrf_for(h_elsa, "/dashboard")},
        follow=False)
    st, html, _ = h_elsa.get(f"/games/{g_ps}")
    check("the holder's switch back restores glyphs",
          "♟" in html and "CDR" not in html)
    html = home(elsa)
    check("the character page names all six military roles",
          all(r in html for r in ("Commander", "Air Power",
                                  "Artillery", "Sniper",
                                  "Special Forces", "Infantry")))
    check("the marks are labelled placeholders",
          "placeholder" in html)
    st, _, _ = elsa.post("/character/piece-set", {
        "set_id": "classic", "csrf": csrf_for(elsa, "/character")},
        follow=False)
    st, html, _ = elsa.get(f"/games/{g_ps}")
    check("the character's switch back restores glyphs exactly",
          "♟" in html and "CDR" not in html)
    act(gail, g_ps, "resign")  # Elsa banks a point in the open season.

    # ------------------------------------------- farming the season --
    for _ in range(5):
        resign_win(fenn, gail_id, gail)   # Fenn: 5 — clear second seed.
    for _ in range(9):
        resign_win(elsa, gail_id, gail)   # Elsa: 1 + 9 = 10 — closes it.
    st, html, _ = elsa.get("/ledger")
    # The closed season is the one whose block seeds this title
    # match (no season is open while the match is unsettled).
    closed_no = None
    for n in range(1, 13):
        if f"{ELSA} (challenger)" in season_block(html, n):
            closed_no = n
            break
    s_open = season_block(html, closed_no) if closed_no else ""
    check("the farmed season is closed by the tenth point",
          closed_no is not None and "This season is closed" in s_open)
    check("the title match is seeded leader vs second seed",
          f"{ELSA} (challenger)" in s_open
          and f"{FENN} (defender)" in s_open)

    # ------------------------------ the plate BEFORE the title settles
    html = home(elsa)
    check("the points leader carries NO plate before the title",
          PLATE not in html)
    st, html, _ = elsa.get("/ledger")
    s_closed = season_block(html, closed_no)
    check("no plate beside the leader in the frozen standings",
          badged(ELSA) not in s_closed
          and f"<td>{ELSA}</td>" in s_closed)
    check("the plate stays on the reigning champion meanwhile",
          badged(champ0) in html)
    legs = pair_games4(home(elsa), ELSA, FENN)
    check("two title legs wait", len(legs) == 2, f"legs={legs}")
    leg1 = legs[0][0] if legs else -1
    st, html, _ = elsa.get(f"/games/{leg1}")
    check("no plate in a title leg's header before the settle",
          badged(ELSA) not in html and badged(FENN) not in html)
    st, _, _ = elsa.post("/seats", {
        "pace_tier": "Daily", "color_pref": "either", "note": "",
        "csrf": csrf_for(elsa, "/seats")}, follow=False)
    st, html, _ = elsa.get("/seats")
    m = re.search(r"/seats/(\d+)/withdraw", html)
    elsa_seat = int(m.group(1)) if m else None
    check("no plate beside the leader on the seats board",
          badged(ELSA) not in html and elsa_seat is not None)
    elsa.post(f"/seats/{elsa_seat}/withdraw",
              {"csrf": csrf_for(elsa, "/seats")}, follow=False)

    # ------------------------------------------------ settle title ---
    for gid, _, _ in legs:
        act(fenn, gid, "resign")  # the defender resigns both legs.
    st, html, _ = elsa.get("/ledger")
    s_closed = season_block(html, closed_no)
    check("the champion is crowned on the season's record",
          "Champion:" in s_closed and f"<strong>{ELSA}</strong>"
          in s_closed)
    check("the plate lands on the new champion's champion line",
          badged(ELSA) in s_closed)
    check("the plate leaves the old champion everywhere",
          badged(champ0) not in html)
    html = home(elsa)
    check("the plate rides the champion's own home",
          f"<h2>{ELSA} {PLATE}" in html)
    check("the loser of the title match carries no plate",
          badged(FENN) not in home(fenn)
          and f"<h2>{FENN} {PLATE}" not in home(fenn))
    st, html, _ = elsa.get(f"/games/{leg1}")
    check("the plate rides a title game's header",
          badged(ELSA) in html)
    st, _, _ = elsa.post("/seats", {
        "pace_tier": "Weekly", "color_pref": "either", "note": "",
        "csrf": csrf_for(elsa, "/seats")}, follow=False)
    st, html, _ = elsa.get("/seats")
    check("the plate rides the seats board",
          badged(ELSA) in html)
    m = re.search(r"/seats/(\d+)/withdraw", html)
    if m:
        elsa.post(f"/seats/{m.group(1)}/withdraw",
                  {"csrf": csrf_for(elsa, "/seats")}, follow=False)
    st, html, _ = elsa.get("/porch")
    check("the plate NEVER rides the porch", PLATE not in html)
    st, body = api("/api/porch", {"token": elsa_tok})
    check("the plate NEVER rides the porch-light payload",
          st == 200 and "plate" not in body, f"{st}")

    # --------------------------------- transfer at the next decision --
    for _ in range(2):
        resign_win(elsa, gail_id, gail)   # Elsa banks 2 in season N+1.
    for _ in range(10):
        resign_win(fenn, gail_id, gail)   # Fenn races to ten — closes.
    st, html, _ = fenn.get("/ledger")
    s_next = season_block(html, closed_no + 1)
    check("the next season closes with a title match seeded",
          f"{FENN} (challenger)" in s_next
          and f"{ELSA} (defender)" in s_next)
    html = home(elsa)
    check("mid-match, the plate still rides the reigning champion",
          f"<h2>{ELSA} {PLATE}" in html)
    check("mid-match, the challenger carries no plate",
          badged(FENN) not in home(fenn)
          and f"<h2>{FENN} {PLATE}" not in home(fenn))
    legs = pair_games4(home(fenn), FENN, ELSA)
    check("the defence's two legs wait", len(legs) == 2,
          f"legs={legs}")
    for gid, _, _ in legs:
        act(elsa, gid, "resign")  # the champion resigns both legs.
    st, html, _ = fenn.get("/ledger")
    check("a decided match moves the plate to the new champion",
          badged(FENN) in html)
    check("the plate is gone from the dethroned champion",
          badged(ELSA) not in html)
    check("the new champion's home carries the plate",
          f"<h2>{FENN} {PLATE}" in home(fenn))
    check("the old champion's home is bare again",
          badged(ELSA) not in home(elsa)
          and f"<h2>{ELSA} {PLATE}" not in home(elsa))

    print()
    if FAILURES:
        print(f"REHEARSAL FAILED: {len(FAILURES)} check(s): {FAILURES}")
        return 1
    print("REHEARSAL PASSED: all item 6 + D8 flows verified.")
    return 0


if __name__ == "__main__":
    sys.exit(vacancy_main() if VACANCY else main())
