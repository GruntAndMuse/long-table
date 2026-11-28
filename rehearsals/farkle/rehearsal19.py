#!/usr/bin/env python3
"""The Long Table — Farkle engine rehearsal (module #1, staged).

In-process, no server: the pure engine under scripted dice, the
seed chain under independent recomputation, and the purity
contract under an AST audit. This is where the LAW is proven
exactly (FARKLE-RULES.md, value for value) — the HTTP suite
(rehearsal18) proves the doors; this suite proves the game.

  python3 rehearsal19.py [base-url-ignored]
"""
import ast
import copy
import hashlib
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(HERE, "app")
sys.path.insert(0, APP_DIR)

os.environ.setdefault("DATABASE_URL",
                      "sqlite:////tmp/lt-rehearsal19.db")
os.environ.setdefault("LT_ADMIN_EMAIL", "admin@lane.test")
os.environ.setdefault("LT_ADMIN_PASSWORD", "FarkleLane-2026-Test")
os.environ.setdefault("LT_COOKIE_SECURE", "0")

import farkle_engine  # noqa: E402
from farkle_engine import (FarkleError, apply_action, best_keep,  # noqa: E402
                           score_selection, view)

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


class Script:
    """A roller with a script: each entry is the dice list for one
    roll; the entry's length must equal the requested count (the
    engine's dice_available is itself under test)."""

    def __init__(self, rolls):
        self.rolls = list(rolls)
        self.asked = []

    def __call__(self, n):
        self.asked.append(n)
        dice = self.rolls.pop(0)
        assert len(dice) == n, f"scripted {len(dice)} dice, engine" \
                               f" asked for {n}"
        return list(dice)


def expect_error(name, fn, needle=None):
    try:
        fn()
    except FarkleError as e:
        check(name, needle is None or needle in str(e), str(e))
        return
    check(name, False, "no FarkleError raised")


def started(players, script):
    """A game with everyone accepted; returns (state, script)."""
    state, _ = apply_action(None, players[0],
                            {"type": "create", "players": players},
                            script)
    for p in players[1:]:
        state, _ = apply_action(state, p, {"type": "accept"}, script)
    assert state["status"] == "active"
    return state


def main():
    # ---- the scoring law, value for value ------------------------
    vectors = [
        ([1], 100), ([5], 50), ([2], None), ([6], None),
        ([1, 1, 1], 1000), ([2, 2, 2], 200), ([3, 3, 3], 300),
        ([4, 4, 4], 400), ([5, 5, 5], 500), ([6, 6, 6], 600),
        ([1, 1, 1, 1], 2000), ([2, 2, 2, 2], 400),
        ([6, 6, 6, 6], 1200), ([1] * 5, 4000), ([5] * 5, 2000),
        ([1] * 6, 8000), ([4] * 6, 3200), ([2] * 6, 1600),
        ([1, 2, 3, 4, 5, 6], 1500),          # the straight
        ([2, 2, 3, 3, 4, 4], 1500),          # three pairs
        ([1, 1, 5, 5, 2, 2], 1500),          # pairs beat singles
        ([2, 2, 2, 5, 5, 5], 2500),          # two triplets
        ([1, 1, 1, 2, 2, 2], 2500),          # ... even 1s + 2s
        ([1, 5], 150), ([1, 1, 5], 250), ([5, 5], 100),
        ([1, 1, 1, 1, 5], 2050), ([3, 3, 3, 1], 400),
        ([1, 2], None),          # a dead die poisons the selection
        ([2, 3], None), ([2, 2], None),      # a bare pair is nothing
        ([2, 2, 2, 2, 3, 3], None),          # 4oak + dead pair: no
        ([1, 2, 3, 4, 5, 5], None),          # near-straight: no
        ([], None),
    ]
    bad = [(d, score_selection(d), w) for d, w in vectors
           if score_selection(d) != w]
    check("scoring table: 34 vectors, value for value", not bad,
          f"{bad}")
    bk = [([2, 2, 3, 4, 6, 6], None), ([3, 3, 4, 4, 6, 6],
           (1500, [3, 3, 4, 4, 6, 6])),
          ([1, 2, 3, 4, 6, 6], (100, [1])),
          ([5, 5, 5, 2, 3, 4], (500, [5, 5, 5])),
          ([2, 2, 2, 2, 3, 3], (400, [2, 2, 2, 2])),
          ([1, 1, 5, 5, 2, 2], (1500, [1, 1, 2, 2, 5, 5])),
          ([1, 5, 2, 3, 4, 4], (150, [1, 5])),
          ([1, 5, 2, 3, 4, 6], (1500, [1, 2, 3, 4, 5, 6]))]
    bad = [(d, best_keep(d), w) for d, w in bk if best_keep(d) != w]
    check("best_keep: strongest legal set-aside, farkle = None",
          not bad, f"{bad}")

    # ---- creation + invitation law --------------------------------
    s = Script([])
    expect_error("create with one player is refused",
                 lambda: apply_action(None, 1,
                                      {"type": "create",
                                       "players": [1]}, s))
    expect_error("create with five players is refused",
                 lambda: apply_action(None, 1,
                                      {"type": "create",
                                       "players": [1, 2, 3, 4, 5]},
                                      s))
    expect_error("create with a duplicated player is refused",
                 lambda: apply_action(None, 1,
                                      {"type": "create",
                                       "players": [1, 2, 2]}, s))
    expect_error("create by a non-first seat is refused",
                 lambda: apply_action(None, 2,
                                      {"type": "create",
                                       "players": [1, 2]}, s))
    state, ev = apply_action(None, 1, {"type": "create",
                                       "players": [1, 2]}, Script([]))
    check("create seats the creator accepted, the invitee waiting",
          state["status"] == "pending"
          and state["accepted"] == {"1": True})
    expect_error("the creator cannot decline their own invitation",
                 lambda: apply_action(state, 1, {"type": "decline"},
                                      Script([])))
    st2, _ = apply_action(state, 2, {"type": "decline"}, Script([]))
    check("a decline ends the game before it starts",
          st2["status"] == "declined")
    expect_error("a declined game takes no accept",
                 lambda: apply_action(st2, 2, {"type": "accept"},
                                      Script([])))
    expect_error("a stranger cannot act in a game",
                 lambda: apply_action(state, 99, {"type": "accept"},
                                      Script([])))

    # ---- a farkle bust loses the turn total -----------------------
    sc = Script([[1, 5, 2, 3, 4, 6], [2, 3, 4, 6]])
    state = started([1, 2], sc)
    state, ev = apply_action(state, 1, {"type": "roll"}, sc)
    check("a scoring roll waits for a decision",
          state["turn"]["phase"] == "await_decision"
          and ev[-1]["type"] == "rolled")
    state, ev = apply_action(state, 1,
                             {"type": "keep_roll", "keep": [1, 5]},
                             sc)
    types = [e["type"] for e in ev]
    check("keep + a dead roll is a farkle: turn total lost, turn"
          " passes", "farkle" in types
          and ev[types.index("farkle")]["lost"] == 150
          and state["turn"]["seat"] == 1
          and state["scores"]["1"] == 0)

    # ---- hot dice carries the turn total ---------------------------
    sc = Script([[1, 1, 1, 5, 5, 5], [1, 1, 1, 5, 5, 5],
                 [2, 2, 2, 5, 5, 5], [1, 2, 3, 4, 6, 6]])
    state = started([1, 2], sc)
    state, _ = apply_action(state, 1, {"type": "roll"}, sc)
    state, ev = apply_action(
        state, 1, {"type": "keep_roll",
                   "keep": [1, 1, 1, 5, 5, 5]}, sc)
    check("setting aside all six is hot dice: fresh six, total"
          " carried", any(e["type"] == "hot_dice" for e in ev)
          and state["turn"]["turn_total"] == 2500
          and state["turn"]["dice_available"] == 6
          and sc.asked == [6, 6])
    state, _ = apply_action(
        state, 1, {"type": "keep_roll",
                   "keep": [1, 1, 1, 5, 5, 5]}, sc)
    state, _ = apply_action(
        state, 1, {"type": "keep_roll",
                   "keep": [2, 2, 2, 5, 5, 5]}, sc)
    check("three hot-dice rounds accumulate in one turn",
          state["turn"]["turn_total"] == 7500)
    state, ev = apply_action(state, 1, {"type": "bank",
                                        "keep": [1]}, sc)
    check("banking pays the whole carried total",
          state["scores"]["1"] == 7600
          and any(e["type"] == "banked" and e["points"] == 7600
                  for e in ev))

    # ---- partial keeps roll exactly the remaining dice --------------
    sc = Script([[1, 5, 2, 3, 4, 6], [5, 5, 5, 2]])
    state = started([1, 2], sc)
    state, _ = apply_action(state, 1, {"type": "roll"}, sc)
    state, _ = apply_action(state, 1,
                            {"type": "keep_roll", "keep": [1, 5]}, sc)
    check("after keeping 2 of 6, the next roll asks for 4 dice",
          sc.asked == [6, 4]
          and state["turn"]["dice_available"] == 4)
    state, _ = apply_action(state, 1,
                            {"type": "bank", "keep": [5, 5, 5]}, sc)
    check("bank = kept points across the whole turn (150 + 500)",
          state["scores"]["1"] == 650)

    # ---- illegal acts ------------------------------------------------
    sc = Script([[1, 5, 2, 3, 4, 6]])
    state = started([1, 2], sc)
    expect_error("banking before any roll is refused",
                 lambda: apply_action(state, 1,
                                      {"type": "bank", "keep": [1]},
                                      sc))
    expect_error("rolling out of turn is refused",
                 lambda: apply_action(state, 2, {"type": "roll"}, sc))
    state, _ = apply_action(state, 1, {"type": "roll"}, sc)
    expect_error("rolling again with a roll on the table is"
                 " refused",
                 lambda: apply_action(state, 1, {"type": "roll"}, sc))
    expect_error("keeping a die that is not in the roll is refused",
                 lambda: apply_action(state, 1,
                                      {"type": "bank", "keep": [3, 3]},
                                      sc))
    expect_error("keeping a die that scores nothing is refused",
                 lambda: apply_action(state, 1,
                                      {"type": "bank", "keep": [1, 2]},
                                      sc))
    expect_error("an empty keep is refused",
                 lambda: apply_action(state, 1,
                                      {"type": "bank", "keep": []},
                                      sc))
    expect_error("an unknown action is refused",
                 lambda: apply_action(state, 1, {"type": "dance"},
                                      sc))

    # ---- the input state is never mutated -----------------------------
    frozen = copy.deepcopy(state)
    apply_action(state, 1, {"type": "bank", "keep": [1, 5]},
                 Script([]))
    check("apply_action leaves the input state untouched",
          state == frozen)

    # ---- rotation across four players ----------------------------------
    sc = Script([[2, 3, 4, 6, 2, 3]] * 4)
    state = started([1, 2, 3, 4], sc)
    seats = []
    for p in (1, 2, 3, 4):
        seats.append(state["turn"]["seat"])
        state, _ = apply_action(state, p, {"type": "roll"}, sc)
    check("four players rotate 0,1,2,3 on four farkles",
          seats == [0, 1, 2, 3] and state["turn"]["seat"] == 0)

    # ---- the final round -------------------------------------------------
    # One player banks 10,100 in a single turn: four hot-dice
    # rounds of two triplets (2,500 each) plus a final 100.
    big = [1, 1, 1, 5, 5, 5]
    fin = [1, 2, 3, 4, 6, 6]
    # Roll accounting: the opening roll + one re-roll per
    # keep_roll; the bank keeps from the roll on the table.
    # P1: five big rolls (keeps: the first four = 10,000) and a
    # 100 banked off the fifth. P2: one dead roll.
    sc = Script([big] * 5 + [[2, 3, 4, 6, 2, 3]])
    state = started([1, 2], sc)
    state, _ = apply_action(state, 1, {"type": "roll"}, sc)
    for _ in range(4):
        state, _ = apply_action(state, 1,
                                {"type": "keep_roll", "keep": big},
                                sc)
    state, ev = apply_action(state, 1, {"type": "bank",
                                        "keep": [1]}, sc)
    check("banking past the target opens the final round",
          state["scores"]["1"] == 10100 and state["final_round"]
          and state["turn"]["seat"] == 1)
    state, ev = apply_action(state, 2, {"type": "roll"}, sc)
    check("after the last player's turn the game is finished —"
          " the trigger does not play again",
          state["status"] == "finished"
          and state["winners"] == [1])
    # a tie at the top stands as a tie: player 2 matches the
    # trigger's 10,100 exactly in their final-round turn (four
    # big keeps = 10,000, banked off a fin roll's single 1).
    one_turn = [big] * 4 + [fin]
    sc = Script(one_turn + one_turn)
    state = started([1, 2], sc)
    state, _ = apply_action(state, 1, {"type": "roll"}, sc)
    for _ in range(4):
        state, _ = apply_action(state, 1,
                                {"type": "keep_roll", "keep": big},
                                sc)
    state, _ = apply_action(state, 1, {"type": "bank",
                                       "keep": [1]}, sc)
    state, _ = apply_action(state, 2, {"type": "roll"}, sc)
    for _ in range(4):
        state, _ = apply_action(state, 2,
                                {"type": "keep_roll", "keep": big},
                                sc)
    state, _ = apply_action(state, 2, {"type": "bank",
                                       "keep": [1]}, sc)
    check("an exact tie at the top names both players winners",
          state["status"] == "finished"
          and state["winners"] == [1, 2]
          and state["scores"]["1"] == state["scores"]["2"] == 10100)

    # ---- the view ------------------------------------------------------
    v = view(state, 1)
    check("the view carries no seed material, at any depth",
          "seed" not in str(v).lower().replace("seed_commit", ""))
    check("the view names the viewer's legal actions",
          view(state, 1)["legal_actions"] == [])
    sc = Script([])
    fresh = started([1, 2], sc)
    check("legal actions follow the turn and the phase",
          view(fresh, 1)["legal_actions"] == ["roll"]
          and view(fresh, 2)["legal_actions"] == [])

    # ---- purity: the engine's imports and reach -------------------------
    src = open(os.path.join(APP_DIR, "farkle_engine.py")).read()
    tree = ast.parse(src)
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imports.add((node.module or "").split(".")[0])
    check("the engine imports only its allowlist (copy, itertools)",
          imports <= {"copy", "itertools"}, f"{sorted(imports)}")
    banned = {"open", "eval", "exec", "__import__", "input",
              "compile"}
    called = {n.func.id for n in ast.walk(tree)
              if isinstance(n, ast.Call)
              and isinstance(n.func, ast.Name)}
    check("the engine calls no I/O or dynamic-evaluation builtin",
          not (called & banned), f"{sorted(called & banned)}")

    # ---- the seed chain, independently recomputed -----------------------
    import app as table_app
    seed = "0123456789abcdef" * 4
    ok = True
    for idx in (1, 2, 3, 17, 250):
        for n in (1, 4, 6):
            digest = hashlib.sha256(f"{seed}:{idx}".encode()).digest()
            rng = random.Random(int.from_bytes(digest[:8], "big"))
            want = [rng.randint(1, 6) for _ in range(n)]
            if table_app.replay_dice(seed, idx, n) != want:
                ok = False
            if table_app._seed_commit(seed, idx) \
                    != hashlib.sha256(digest).hexdigest():
                ok = False
    check("replay_dice + seed commitments match an independent"
          " recomputation of the chain", ok)
    tray = table_app._DiceTray(seed, 1)
    dealt = [tray(6), tray(4), tray(6)]
    check("the dice tray deals the chain in order and records it",
          dealt == [table_app.replay_dice(seed, 1, 6),
                    table_app.replay_dice(seed, 2, 4),
                    table_app.replay_dice(seed, 3, 6)]
          and [r[0] for r in tray.rolls] == [1, 2, 3])

    print(f"\n{'ALL PASS' if not FAILURES else 'FAILURES: ' + ', '.join(FAILURES)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
