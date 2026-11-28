#!/usr/bin/env python3
"""The Long Table — Phase 1 (chess module) rehearsal. Test data only.

Runs against a running instance (a local install or the Docker stack):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal1.py http://127.0.0.1:8000

Covers: challenge create (colors as created) -> non-participant accept
refused (403) -> creator-accept refused (400) -> accept; wrong-turn move
refused; illegal move refused server-side; a full game to checkmate
(Scholar's mate) with the result derived from the replayed record; PGN
export whose SAN list equals the stored move list exactly; resignation;
draw offer / decline / lapse-on-move / accept; threefold-repetition claim
refused early, then valid; fifty-move claim refused early, then valid
(a generated 112-ply sequence whose last 100 plies are pawn- and
capture-free, verified with python-chess before a single request);
shelve -> moves refused -> resume; a third character spectating a live
game read-only and refused move + resign (403); a holder spectating their
own character's game (D6) and refused a move; an uninvolved holder
refused the game page (404); your-move + waiting-challenge indicators on
character homes; the browse list.
"""
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

BASE = sys.argv[1].rstrip("/")
ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]
PW = "rehearsal-password-1"
FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


class Client:
    def __init__(self, ua="Rehearsal1/1.0"):
        self.jar = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))
        self.ua = ua

    def req(self, method, path, data=None, follow=True):
        headers = {"User-Agent": self.ua}
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        r = urllib.request.Request(BASE + path, data=body, headers=headers,
                                   method=method)
        if not follow:
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None
            opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(self.jar), NoRedirect())
            try:
                resp = opener.open(r)
                return resp.status, resp.read().decode(), resp.headers
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode(), e.headers
        try:
            resp = self.opener.open(r)
            return resp.status, resp.read().decode(), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

    def get(self, path):
        return self.req("GET", path)

    def post(self, path, data, follow=True):
        return self.req("POST", path, data=data, follow=follow)


def csrf_of(html):
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    return m.group(1) if m else None


def setup_character(admin, holder_email, name):
    """Create holder + approved character + signed-in character client."""
    st, html, _ = admin.get("/admin")
    st, _, _ = admin.post("/admin/holders",
                          {"email": holder_email, "password": PW,
                           "csrf": csrf_of(html)}, follow=False)
    assert st in (302, 303), f"holder create {st}"
    holder = Client()
    st, _, _ = holder.post("/login", {"email": holder_email, "password": PW},
                           follow=False)
    assert st in (302, 303), f"holder login {st}"
    st, html, _ = holder.get("/dashboard")
    st, _, hdrs = holder.post(
        "/characters", {"name": name, "about": f"{name}, rehearsal piece.",
                        "csrf": csrf_of(html)}, follow=False)
    cid = re.search(r"/characters/(\d+)", hdrs.get("Location", "")).group(1)
    st, html, _ = holder.get(f"/characters/{cid}")
    csrf = csrf_of(html)
    holder.post(f"/characters/{cid}/approve", {"csrf": csrf}, follow=False)
    st, html, _ = holder.post(f"/characters/{cid}/issue-token",
                              {"csrf": csrf})
    token = re.search(r'<code class="token">([^<]+)</code>', html).group(1)
    char = Client()
    st, _, _ = char.post("/character-login", {"token": token}, follow=False)
    assert st in (302, 303), f"character login {st}"
    return holder, char, int(cid)


def csrf_for(client, path="/character"):
    st, html, _ = client.get(path)
    return csrf_of(html)


def challenge(creator, opponent_id, color):
    st, html, _ = creator.get("/games/new")
    st, _, hdrs = creator.post(
        "/games", {"opponent": str(opponent_id), "color": color,
                   "csrf": csrf_of(html)}, follow=False)
    assert st in (302, 303), f"challenge create {st}"
    return int(re.search(r"/games/(\d+)", hdrs.get("Location", "")).group(1))


def accept(char, gid):
    st, _, _ = char.post(f"/games/{gid}/accept",
                         {"csrf": csrf_for(char, f"/games/{gid}")},
                         follow=False)
    return st


def play(char, gid, san):
    st, _, _ = char.post(f"/games/{gid}/move",
                         {"move": san, "csrf": csrf_for(char, f"/games/{gid}")},
                         follow=False)
    return st


def act(char, gid, action, extra=None):
    data = {"csrf": csrf_for(char, f"/games/{gid}")}
    if extra:
        data.update(extra)
    st, _, _ = char.post(f"/games/{gid}/{action}", data, follow=False)
    return st


def pgn_sans(client, gid):
    st, body, _ = client.get(f"/games/{gid}/pgn")
    assert st == 200, f"pgn fetch {st}"
    text = "\n".join(l for l in body.splitlines() if not l.startswith("["))
    toks = []
    for t in text.split():
        if re.fullmatch(r"\d+\.(\.\.)?", t):
            continue
        if t in ("1-0", "0-1", "1/2-1/2", "*"):
            continue
        toks.append(t)
    return toks, body


def expected_snapshots(sans):
    """Independent python-chess derivation of the game page's snapshot
    payload (captures by replay, en passant included; stacks sorted by
    value, highest first; net in the page's plain form)."""
    import chess
    glyphs = {"K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙",
              "k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}
    vals = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
            chess.ROOK: 3, chess.QUEEN: 5}
    board = chess.Board()
    taken = {chess.WHITE: [], chess.BLACK: []}

    def snap(label):
        tw = sorted(taken[chess.WHITE], key=lambda t: -vals[t])
        tb = sorted(taken[chess.BLACK], key=lambda t: -vals[t])
        net = sum(vals[t] for t in tw) - sum(vals[t] for t in tb)
        return {"fen": board.fen(), "label": label,
                "taken_by_white": "".join(
                    glyphs[chess.Piece(t, chess.BLACK).symbol()]
                    for t in tw),
                "taken_by_black": "".join(
                    glyphs[chess.Piece(t, chess.WHITE).symbol()]
                    for t in tb),
                "net": (f"White +{net}" if net > 0
                        else f"Black +{-net}" if net < 0 else "")}

    out = [snap("Start")]
    for i, san in enumerate(sans):
        mv = board.parse_san(san)
        cap = (chess.PAWN if board.is_en_passant(mv)
               else board.piece_type_at(mv.to_square)
               if board.is_capture(mv) else None)
        if cap is not None:
            taken[board.turn].append(cap)
        board.push(mv)
        ply = i + 1
        num = (ply + 1) // 2
        out.append(snap(f"{num}. {san}" if ply % 2
                        else f"{num}...{san}"))
    return out


def fifty_move_sequence():
    """112 plies; the last 100 are pawn- and capture-free and the final
    position is claimable under the fifty-move rule. Deterministic."""
    import random
    from collections import Counter

    import chess
    rng = random.Random(0)
    board = chess.Board()
    sans = []
    for san in ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5",
                "d3", "d6", "Be3", "Bb6", "Qe2", "Qe7"]:
        sans.append(board.san(board.parse_san(san)))
        board.push_san(san)
    counts = Counter([board._transposition_key()])
    plies = 0
    while plies < 100:
        cands = []
        for mv in board.legal_moves:
            if board.piece_type_at(mv.from_square) == chess.PAWN:
                continue
            if board.is_capture(mv):
                continue
            board.push(mv)
            ok = (not board.is_checkmate() and not board.is_stalemate()
                  and counts[board._transposition_key()] < 4)
            board.pop()
            if ok:
                cands.append(mv)
        assert cands, "fifty-move generator stuck"
        mv = rng.choice(cands)
        sans.append(board.san(mv))
        board.push(mv)
        counts[board._transposition_key()] += 1
        plies += 1
    assert board.halfmove_clock >= 100 and board.can_claim_fifty_moves()
    assert not board.is_game_over()
    return sans


def main():
    stamp = str(int(time.time()))[-6:]
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW}, follow=False)
    check("admin login", st in (302, 303), f"status={st}")

    h_a, alpha, alpha_id = setup_character(
        admin, f"p1-a-{stamp}@example.com", f"Alpha {stamp}")
    h_b, bravo, bravo_id = setup_character(
        admin, f"p1-b-{stamp}@example.com", f"Bravo {stamp}")
    h_c, charlie, charlie_id = setup_character(
        admin, f"p1-c-{stamp}@example.com", f"Charlie {stamp}")
    check("three characters set up", True)

    # ---- Game 1: challenge flow + Scholar's mate -------------------------
    g1 = challenge(alpha, bravo_id, "white")
    st, html, _ = bravo.get(f"/games/{g1}")
    check("pending game page shows the wait", "waiting" in html)
    st = act(charlie, g1, "accept")
    check("non-participant cannot accept (403)", st == 403, f"status={st}")
    st = act(alpha, g1, "accept")
    check("challenger cannot accept own challenge (400)", st == 400,
          f"status={st}")
    st = accept(bravo, g1)
    check("challenged player accepts", st in (302, 303), f"status={st}")
    st = play(bravo, g1, "e5")
    check("wrong-turn move refused (400)", st == 400, f"status={st}")
    st = play(alpha, g1, "e5")
    check("illegal move refused server-side (400)", st == 400,
          f"status={st}")
    st = play(alpha, g1, "Zz9")
    check("nonsense move refused server-side (400)", st == 400,
          f"status={st}")
    line = [("e4", alpha), ("e5", bravo), ("Bc4", alpha), ("Nc6", bravo),
            ("Qh5", alpha), ("Nf6", bravo), ("Qxf7", alpha)]
    ok = all(play(c, g1, s) in (302, 303) for s, c in line)
    check("scholar's mate line plays", ok)
    st, html, _ = alpha.get(f"/games/{g1}")
    check("game 1 finished 1-0 by checkmate",
          "Result: 1-0" in html and "checkmate" in html)
    sans, pgn = pgn_sans(alpha, g1)
    check("PGN export SANs equal the stored move list",
          sans == ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"],
          f"sans={sans}")
    check("PGN headers carry players + result",
          f'[White "Alpha {stamp}"]' in pgn and '[Result "1-0"]' in pgn)

    # ---- Game 2: spectating on a live game + resignation ------------------
    g2 = challenge(bravo, alpha_id, "black")  # Bravo takes Black
    st = accept(alpha, g2)
    check("game 2 accepted (colors as created)", st in (302, 303))
    st, html, _ = alpha.get(f"/games/{g2}")
    check("game 2: Alpha is White and to move", "to move" in html
          and f"Alpha {stamp} (White)" in html)
    st, html, _ = charlie.get(f"/games/{g2}")
    check("third character spectates a live game (200)",
          st == 200 and "read-only" in html, f"status={st}")
    st = play(charlie, g2, "e4")
    check("spectator character cannot move (403)", st == 403,
          f"status={st}")
    st = act(charlie, g2, "resign")
    check("spectator character cannot resign a game (403)", st == 403,
          f"status={st}")
    st, html, _ = h_a.get(f"/games/{g2}")
    check("holder spectates own character's game live (D6, 200)",
          st == 200 and "read-only" in html, f"status={st}")
    st, _, hdrs = h_a.post(f"/games/{g2}/move",
                           {"move": "e4",
                            "csrf": csrf_for(h_a, "/dashboard")},
                           follow=False)
    check("holder cannot move in a spectated game",
          st in (302, 303) and "character-login" in hdrs.get("Location", ""),
          f"status={st}")
    st, _, _ = h_c.get(f"/games/{g2}")
    check("uninvolved holder cannot see the game (404)", st == 404,
          f"status={st}")
    st = play(alpha, g2, "e4")
    check("game 2 first move plays", st in (302, 303))
    st = act(bravo, g2, "resign")
    check("resignation accepted", st in (302, 303), f"status={st}")
    st, html, _ = alpha.get(f"/games/{g2}")
    check("game 2 finished 1-0 by resignation",
          "Result: 1-0" in html and "resignation" in html)

    # ---- Game 3: draw offer / decline / lapse / accept ---------------------
    g3 = challenge(alpha, bravo_id, "white")
    accept(bravo, g3)
    play(alpha, g3, "e4")
    play(bravo, g3, "e5")
    st = act(alpha, g3, "draw-offer")
    check("draw offer made", st in (302, 303), f"status={st}")
    st = act(bravo, g3, "draw-decline")
    check("draw offer declined", st in (302, 303), f"status={st}")
    st, html, _ = alpha.get(f"/games/{g3}")
    check("game 3 still in progress after decline", "In progress" in html)
    act(bravo, g3, "draw-offer")
    st = play(alpha, g3, "Nf3")
    check("move against an outstanding offer plays (offer lapses)",
          st in (302, 303), f"status={st}")
    st = act(bravo, g3, "draw-accept")
    check("lapsed offer cannot be accepted (400)", st == 400,
          f"status={st}")
    act(alpha, g3, "draw-offer")
    st = act(bravo, g3, "draw-accept")
    check("draw offer accepted", st in (302, 303), f"status={st}")
    st, html, _ = alpha.get(f"/games/{g3}")
    check("game 3 finished 1/2-1/2 by agreement",
          "Result: 1/2-1/2" in html and "draw by agreement" in html)

    # ---- Game 4: threefold claim -------------------------------------------
    g4 = challenge(alpha, bravo_id, "white")
    accept(bravo, g4)
    for san, c in [("Nf3", alpha), ("Nf6", bravo),
                   ("Ng1", alpha), ("Ng8", bravo)]:
        play(c, g4, san)
    st = act(alpha, g4, "claim-draw", {"kind": "threefold"})
    check("threefold claim after one cycle refused (400)", st == 400,
          f"status={st}")
    play(alpha, g4, "Nf3")
    st = act(alpha, g4, "claim-draw", {"kind": "threefold"})
    check("claim by the player not to move refused (400)", st == 400,
          f"status={st}")
    for san, c in [("Nf6", bravo), ("Ng1", alpha), ("Ng8", bravo)]:
        play(c, g4, san)
    st = act(alpha, g4, "claim-draw", {"kind": "threefold"})
    check("threefold claim after two cycles accepted", st in (302, 303),
          f"status={st}")
    st, html, _ = alpha.get(f"/games/{g4}")
    check("game 4 finished 1/2-1/2 by threefold claim",
          "Result: 1/2-1/2" in html and "threefold" in html)

    # ---- Game 5: fifty-move claim -------------------------------------------
    seq = fifty_move_sequence()
    check("fifty-move sequence generated + self-verified", len(seq) == 112)
    g5 = challenge(alpha, bravo_id, "white")
    accept(bravo, g5)
    ok = True
    for i, san in enumerate(seq):
        st = play(alpha if i % 2 == 0 else bravo, g5, san)
        if st not in (302, 303):
            ok = False
            break
        if i == 59:
            mover = alpha if (i + 1) % 2 == 0 else bravo
            stc = act(mover, g5, "claim-draw", {"kind": "fifty"})
            check("fifty-move claim at ply 60 refused (400)", stc == 400,
                  f"status={stc}")
    check("112-ply sequence plays in full", ok)
    st = act(alpha, g5, "claim-draw", {"kind": "fifty"})
    check("fifty-move claim at ply 112 accepted", st in (302, 303),
          f"status={st}")
    st, html, _ = alpha.get(f"/games/{g5}")
    check("game 5 finished 1/2-1/2 by fifty-move claim",
          "Result: 1/2-1/2" in html and "fifty-move claim" in html)
    sans, _ = pgn_sans(alpha, g5)
    check("game 5 PGN SANs equal the played sequence exactly",
          sans == seq, f"pgn={len(sans)} seq={len(seq)}")

    # ---- Game 6: shelve / resume ---------------------------------------------
    g6 = challenge(alpha, bravo_id, "white")
    accept(bravo, g6)
    st = act(alpha, g6, "shelve")
    check("game shelved", st in (302, 303), f"status={st}")
    st = play(alpha, g6, "e4")
    check("move in a shelved game refused (400)", st == 400, f"status={st}")
    st = act(bravo, g6, "resume")
    check("either player can resume", st in (302, 303), f"status={st}")
    st = play(alpha, g6, "e4")
    check("move plays after resume", st in (302, 303), f"status={st}")

    # ---- Game 7: captured stacks + time reel --------------------------------
    # Line carries a normal capture, an en-passant capture (3. exd6) and
    # a promotion WITH capture (5. cxb8=Q, the promoted queen then taken
    # — the stack must show a queen for Black, which only replay-exact
    # capture recording gets right).
    cap_line = ["e4", "a6", "e5", "d5", "exd6", "e6", "dxc7", "Nf6",
                "cxb8=Q", "Rxb8", "Bc4", "b5", "Bxb5+", "axb5"]
    gcap = challenge(alpha, bravo_id, "white")
    accept(bravo, gcap)
    ok = all(play(alpha if i % 2 == 0 else bravo, gcap, s) in (302, 303)
             for i, s in enumerate(cap_line))
    check("captures line plays (ep + promotion)", ok)
    st, html, _ = alpha.get(f"/games/{gcap}")
    m = re.search(r'id="lt-snapshots">(.*?)</script>', html, re.S)
    import json as _json
    payload = _json.loads(m.group(1)) if m else []
    expect = expected_snapshots(cap_line)
    check("snapshot payload has N+1 entries",
          len(payload) == len(cap_line) + 1,
          f"payload={len(payload)}")
    check("snapshot payload equals the independent derivation in full",
          payload == expect)
    check("mid-index (en-passant) FEN + stacks match",
          len(payload) > 5 and payload[5]["fen"] == expect[5]["fen"]
          and payload[5]["taken_by_white"] == "♟"
          and payload[5]["taken_by_black"] == ""
          and payload[5]["net"] == "White +1",
          f"idx5={payload[5] if len(payload) > 5 else None}")
    check("final stacks + net rendered on the page",
          'id="lt-taken-by-white">♞ ♟ ♟ ♟<' in html
          and 'id="lt-taken-by-black">♕ ♗<' in html
          and 'id="lt-material-net">Black +2<' in html)
    check("slider + step controls on the page",
          'id="lt-scrub"' in html and 'max="14"' in html
          and 'id="lt-step-back"' in html and 'id="lt-step-fwd"' in html
          and 'id="lt-reel-read"' in html)
    st, html, _ = alpha.get(f"/games/{g6}")
    check("no captures yet: stacks + net render empty, layout intact",
          'id="lt-taken-by-white"></span>' in html
          and 'id="lt-taken-by-black"></span>' in html
          and 'id="lt-material-net"></p>' in html)
    # Finish the captures game so the indicator checks below see only
    # game 6 as live (Alpha is to move in this one otherwise).
    st = act(alpha, gcap, "resign")
    check("captures game resigned shut", st in (302, 303), f"status={st}")
    st, html, _ = bravo.get(f"/games/{gcap}")
    check("stacks + net still shown on the finished game",
          'id="lt-taken-by-white">♞ ♟ ♟ ♟<' in html
          and 'id="lt-material-net">Black +2<' in html)

    # ---- Indicators + browse ---------------------------------------------------
    st, html, _ = bravo.get("/character")
    check("your-move indicator on the side to move",
          "your move" in html and f"#{g6}" in html)
    st, html, _ = alpha.get("/character")
    check("no your-move indicator on the side that just moved",
          "your move" not in html)
    g7 = challenge(alpha, bravo_id, "white")
    st, html, _ = bravo.get("/character")
    check("waiting-challenge indicator on the challenged home",
          "a challenge waits for you" in html)
    st = act(bravo, g7, "decline")
    check("challenge declined", st in (302, 303), f"status={st}")
    st, html, _ = charlie.get("/games")
    check("browse list shows finished games to a spectator",
          st == 200 and "checkmate" in html, f"status={st}")

    print()
    if FAILURES:
        print(f"PHASE 1 REHEARSAL FAILED: {len(FAILURES)}: {FAILURES}")
        return 1
    print("PHASE 1 REHEARSAL PASSED: all chess flows verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
