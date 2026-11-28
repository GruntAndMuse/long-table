#!/usr/bin/env python3
"""The Long Table — exit-test items 5 + 6 rehearsal: the piece-set
preview and the watch wall. Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py, rehearsal3.py, rehearsal4.py, rehearsal5.py and
rehearsal6.py against the same instance (the suites share one fresh
database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal7.py http://127.0.0.1:8123

Covers items 5 + 6 (owner requests, 2026-11-24):

- the preview (/piece-sets): both signed-in doors admitted, the
  anonymous redirected; every registered set rendered in full —
  all twelve pieces at board size plus a sample board — through
  the one glyph path, so the CLASSIC section still shows classic
  glyphs to a viewer whose own pick is military (each set renders
  as itself); the military placeholders labelled as placeholders;
  the viewer's current pick marked; links from the dashboard and
  the character home.
- the wall (/wall): holders only (the anonymous and a signed-in
  character are redirected to the holder login). Every game in
  progress — active or shelved — is a tile; a finished game and a
  pending challenge are not. Exactness is cross-checked against
  the character games list, which sees every active/shelved game
  in the shared database. Each tile names the players, the pace
  tier, the side to move and the last move; its board renders the
  live position; its captured stacks + material net and its time
  reel payload equal an independent python-chess derivation
  (rehearsal1.expected_snapshots); the reel controls and the
  slide-to-live hint are present per tile. Tiles render in the
  HOLDER's picked set: military for a holder who picked it
  (space-joined token stacks, the glyph map carrying the marks),
  classic for a holder who never picked.
"""
import json
import os
import re
import sys
import time

BASE = sys.argv[1].rstrip("/")
sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers, house pattern)
from rehearsal1 import Client, csrf_of, csrf_for, PW  # noqa: E402
from rehearsal1 import challenge, accept, play, act  # noqa: E402
from rehearsal1 import expected_snapshots  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []

CLASSIC_GLYPHS = "♔♕♖♗♘♙♚♛♜♝♞♟"
MIL_TOKENS = ("CDR", "AIR", "ART", "SNP", "SF", "INF")


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def challenge_tier(creator, opponent_id, color, tier):
    st, html, _ = creator.get("/games/new")
    st, _, hdrs = creator.post(
        "/games", {"opponent": str(opponent_id), "color": color,
                   "pace_tier": tier, "csrf": csrf_of(html)},
        follow=False)
    assert st in (302, 303), f"tiered challenge create {st}"
    return int(re.search(r"/games/(\d+)",
                         hdrs.get("Location", "")).group(1))


def tiles_of(html):
    """gid -> tile section html, from a wall page."""
    out = {}
    parts = html.split('<section class="wall-tile"')
    for part in parts[1:]:
        m = re.search(r'data-gid="(\d+)"', part)
        if m:
            out[int(m.group(1))] = part
    return out


def snaps_of(tile_html):
    m = re.search(r'class="wall-snaps">(.*?)</script>', tile_html,
                  re.S)
    return json.loads(m.group(1)) if m else None


def main():
    stamp = str(int(time.time()))[-6:]
    admin = admin_client()
    check("admin login", True)
    holder_a, cha1, a1_id, _ = setup2(
        admin, f"wall-a-{stamp}@example.com", f"WallOne {stamp}")
    st, html, _ = holder_a.get("/dashboard")
    st, _, hdrs = holder_a.post(
        "/characters", {"name": f"WallTwo {stamp}",
                        "about": "Second wall seat.",
                        "csrf": csrf_of(html)}, follow=False)
    a2_id = int(re.search(r"/characters/(\d+)",
                          hdrs.get("Location", "")).group(1))
    st, html, _ = holder_a.get(f"/characters/{a2_id}")
    csrf = csrf_of(html)
    holder_a.post(f"/characters/{a2_id}/approve", {"csrf": csrf},
                  follow=False)
    st, html, _ = holder_a.post(f"/characters/{a2_id}/issue-token",
                                {"csrf": csrf})
    tok_a2 = re.search(r'<code class="token">([^<]+)</code>',
                       html).group(1)
    cha2 = Client()
    cha2.post("/character-login", {"token": tok_a2}, follow=False)
    holder_b, chb1, b1_id, _ = setup2(
        admin, f"wall-b-{stamp}@example.com", f"WallThree {stamp}")
    check("holders + characters set up", True)

    # --------------------------------------------------- games ----
    # An active game with captures both ways and a material net,
    # created under a pace tier: 1. e4 d5 2. exd5 Nf6 3. c4 e6
    # 4. dxe6 Bxe6 — White has taken two pawns, Black one (White +1).
    line = ["e4", "d5", "exd5", "Nf6", "c4", "e6", "dxe6", "Bxe6"]
    g_active = challenge_tier(cha1, a2_id, "white", "Rapid")
    accept(cha2, g_active)
    ok = True
    for i, san in enumerate(line):
        ok = ok and play(cha1 if i % 2 == 0 else cha2,
                         g_active, san) in (302, 303)
    check("the active wall game is played out", ok)
    # A finished game (Fool's mate) — must stay off the wall.
    g_finished = challenge(cha1, b1_id, "white")
    accept(chb1, g_finished)
    for i, san in enumerate(["f3", "e5", "g4", "Qh4"]):
        play(cha1 if i % 2 == 0 else chb1, g_finished, san)
    st, html, _ = cha1.get(f"/games/{g_finished}")
    check("the finished wall game really finished",
          "Result:" in html and "0-1" in html)
    # A shelved game — in progress, resting: on the wall.
    g_shelved = challenge(cha2, b1_id, "white")
    accept(chb1, g_shelved)
    play(cha2, g_shelved, "e4")
    play(chb1, g_shelved, "e5")
    st = act(cha2, g_shelved, "shelve")
    check("the shelved wall game is shelved", st in (302, 303))
    # A pending challenge — not yet a game: off the wall.
    g_pending = challenge(cha2, a1_id, "black")
    check("games staged: active, finished, shelved, pending", True)

    # --------------------------------------------- wall access ----
    anon = Client()
    st, _, hdrs = anon.req("GET", "/wall", follow=False)
    check("the signed-out wall redirects to the holder login",
          st in (302, 303)
          and "/login" in hdrs.get("Location", ""), f"{st}")
    st, _, hdrs = cha1.req("GET", "/wall", follow=False)
    check("a character is not a wall viewer (redirected to login)",
          st in (302, 303)
          and "/login" in hdrs.get("Location", ""), f"{st}")

    # ------------------------------------- wall contents (exact) --
    st, games_html, _ = cha1.get("/games")
    expected = set()
    for m in re.finditer(
            r"<tr>\s*<td>#(\d+)</td>\s*<td>.*?</td>\s*<td>.*?</td>"
            r"\s*<td>(.*?)</td>", games_html, re.S):
        state = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if state.startswith("in progress") or state == "shelved":
            expected.add(int(m.group(1)))
    st, wall, _ = holder_a.get("/wall")
    check("the holder's wall answers", st == 200, f"{st}")
    tiles = tiles_of(wall)
    check("the wall tiles exactly the games in progress",
          set(tiles) == expected,
          f"tiles {sorted(tiles)} vs expected {sorted(expected)}")
    check("the finished game is off the wall",
          g_finished not in tiles)
    check("the pending challenge is off the wall",
          g_pending not in tiles)
    check("the shelved game is on the wall, named as resting",
          g_shelved in tiles and "Shelved" in tiles[g_shelved])

    # ------------------------------------------ the active tile ---
    tile = tiles[g_active]
    check("the tile names both players",
          f"WallOne {stamp}" in tile and f"WallTwo {stamp}" in tile)
    check("the tile carries its pace tier", "Rapid" in tile)
    check("the tile names the side to move and the last move",
          f"WallOne {stamp}" in tile and "4...Bxe6" in tile)
    check("the tile board renders the live position"
          " (the bishop that took on e6)",
          'title="e6"><span class="pcb">♝</span>' in tile
          and 'title="d5"><span' not in tile)
    want = expected_snapshots(line)
    got = snaps_of(tile)
    check("the tile's reel payload equals the independent derivation",
          got == want, f"{got}")
    stack_w = re.search(r'wall-taken-by-white">([^<]*)</span>', tile)
    stack_b = re.search(r'wall-taken-by-black">([^<]*)</span>', tile)
    check("the tile's rendered stacks + net are the live end",
          stack_w and stack_w.group(1) == "♟ ♟"
          and stack_b and stack_b.group(1) == "♙"
          and "White +1" in tile,
          f"{stack_w and stack_w.group(1)} /"
          f" {stack_b and stack_b.group(1)}")
    check("the tile carries its reel controls + the live hint",
          'class="wall-scrub"' in tile and 'max="8"' in tile
          and "slide to the end for live" in tile)

    # --------------------------- tiles in the holder's own set ----
    st, html, _ = holder_a.get("/dashboard")
    holder_a.post("/holder/piece-set",
                  {"set_id": "military", "csrf": csrf_of(html)},
                  follow=False)
    st, wall_m, _ = holder_a.get("/wall")
    tile_m = tiles_of(wall_m)[g_active]
    check("a military holder's tile renders the marks",
          "CDR" in tile_m and "INF" in tile_m
          and "♟" not in tile_m and "♝" not in tile_m)
    snaps_m = snaps_of(tile_m)
    check("... its stacks ride as space-joined tokens",
          snaps_m and snaps_m[-1]["taken_by_white"] == "INF INF"
          and snaps_m[-1]["taken_by_black"] == "INF")
    gm = re.search(r'id="wall-glyphmap">(.*?)</script>', wall_m, re.S)
    check("... and the tile glyph map carries the marks",
          gm and json.loads(gm.group(1)).get("K") == "CDR")
    st, wall_b, _ = holder_b.get("/wall")
    tile_b = tiles_of(wall_b)[g_active]
    check("a holder who never picked still sees classic on the wall",
          "♟" in tile_b and "CDR" not in tile_b)
    st, html, _ = holder_a.get("/dashboard")
    holder_a.post("/holder/piece-set",
                  {"set_id": "classic", "csrf": csrf_of(html)},
                  follow=False)

    # ------------------------------------------------ preview -----
    st, _, hdrs = anon.req("GET", "/piece-sets", follow=False)
    check("the signed-out preview redirects to login",
          st in (302, 303)
          and "/login" in hdrs.get("Location", ""), f"{st}")
    st, prev, _ = holder_b.get("/piece-sets")
    check("the holder preview answers", st == 200, f"{st}")
    chunks = re.split(r"<h2>", prev)
    classic_sec = next((c for c in chunks
                        if c.startswith("Classic")), "")
    mil_sec = next((c for c in chunks
                    if c.startswith("Military")), "")
    check("the preview lays out both registered sets",
          bool(classic_sec) and bool(mil_sec))
    check("the classic section renders all twelve classic pieces",
          all(g in classic_sec for g in CLASSIC_GLYPHS))
    check("the military section renders all six placeholder marks",
          all(t in mil_sec for t in MIL_TOKENS))
    check("the military placeholders are labelled as placeholders",
          "placeholder" in mil_sec)
    check("each section carries a sample board through the glyph"
          " path (the Italian bishop on c4 / c5)",
          'title="c4"><span class="pcw">♗</span>' in classic_sec
          and 'title="c5"><span class="pcb">♝</span>' in classic_sec
          and 'title="c5"><span class="pcb mil">SNP</span>' in mil_sec)
    n_boards = prev.count('<table class="board">')
    check("the preview shows four boards in all (pieces + sample,"
          " per set)", n_boards == 4, f"{n_boards}")
    st, html, _ = holder_b.get("/dashboard")
    holder_b.post("/holder/piece-set",
                  {"set_id": "military", "csrf": csrf_of(html)},
                  follow=False)
    st, prev2, _ = holder_b.get("/piece-sets")
    chunks2 = re.split(r"<h2>", prev2)
    classic2 = next((c for c in chunks2
                     if c.startswith("Classic")), "")
    mil2 = next((c for c in chunks2
                 if c.startswith("Military")), "")
    check("a military viewer's preview still renders CLASSIC as"
          " classic (each set renders as itself)",
          "♔" in classic2 and "CDR" not in classic2)
    check("... and marks the viewer's own pick",
          "your current" in mil2)
    st, html, _ = holder_b.get("/dashboard")
    holder_b.post("/holder/piece-set",
                  {"set_id": "classic", "csrf": csrf_of(html)},
                  follow=False)
    st, prev3, _ = cha1.get("/piece-sets")
    check("a character may open the preview too",
          st == 200 and "Classic" in prev3, f"{st}")
    st, html, _ = holder_b.get("/dashboard")
    check("the dashboard links the wall and the preview",
          'href="/wall"' in html and 'href="/piece-sets"' in html)
    st, html, _ = cha1.get("/character")
    check("the character home links the preview",
          'href="/piece-sets"' in html)

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
