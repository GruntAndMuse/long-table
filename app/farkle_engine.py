"""Farkle — the pure engine of game module #1 at The Long Table.

THE PURITY CONTRACT (the module system's load-bearing wall):
this file performs NO I/O of any kind. It opens no file, no socket,
no database; it reads no clock and no environment; its only imports
are `copy` and `itertools` from the standard library. Everything it
needs arrives as arguments; everything it produces leaves as return
values:

    apply_action(state, actor_id, action, roller)
        -> (new_state, events)

`state` is a plain JSON-shaped dict (or None before creation). The
core owns persistence: it stores the action log and DERIVES the
state by folding the log through this engine — the same discipline
as the chess board, which is never stored, only replayed.

`roller` is the core's seeded dice service, injected as a callable:
roller(n) -> a list of n die values. The engine never generates
randomness itself and never sees a seed; the core records every
roll the engine requests in the audit table, so any game can be
recomputed exactly by replaying its log against the same seeds.

`view(state, viewer_id)` is the module's redaction function: the
core serializes ONLY what view() returns. Farkle's state is public
by nature (dice on a table), so this view is nearly the whole
state — the seam exists because the core, not the module, owns
what crosses the wire, and a hidden-information module (Hanabi)
will cut real secrets at exactly this joint. The game's master
seed is never part of engine state at all: the core keeps it, so
there is nothing here to redact.

The law implemented here is FARKLE-RULES.md, value for value.
"""

import copy
import itertools

# ------------------------------------------------------------- law -----

TARGET = 10000          # banked total that triggers the final round
ENTRY_THRESHOLD = 0     # v1: no "get on the board" minimum (rules doc)
DICE = 6                # dice in a full roll
MIN_PLAYERS = 2
MAX_PLAYERS = 4


class FarkleError(Exception):
    """A refused action: the message is player-facing and the core
    maps it to its door's refusal dialect (400/409 on the lean
    door). Raising is the engine's only error channel — it never
    returns a partial state."""


def _kind_value(face, n):
    """The value of n-of-a-kind of one face, n >= 3: three 1s are
    1000, three of face f are f*100, and each further die doubles
    the value (the adopted progression)."""
    base = 1000 if face == 1 else face * 100
    return base * (2 ** (n - 3))


def _counts(dice):
    c = [0] * 7
    for d in dice:
        c[d] += 1
    return c


def score_selection(dice):
    """The score of a set-aside selection, or None when the
    selection is not fully scoring. A selection scores when its
    dice partition exactly into scoring groups (singles 1/5,
    n-of-a-kind, and — for a full six dice — three pairs, the
    straight, two triplets); the score is the best such partition.
    A selection containing any die that scores nothing returns
    None: such a set-aside is not legal, by the adopted law."""
    dice = tuple(sorted(dice))
    if not dice:
        return None
    memo = {}

    def rec(counts):
        # counts: tuple of 7 (index 0 unused). Returns the best
        # score partitioning exactly these dice, or None.
        if counts in memo:
            return memo[counts]
        total = sum(counts)
        if total == 0:
            return 0
        best = None

        def offer(consumed, value):
            nonlocal best
            rest = tuple(counts[i] - consumed[i] for i in range(7))
            sub = rec(rest)
            if sub is not None:
                cand = value + sub
                if best is None or cand > best:
                    best = cand

        if total == 6:
            faces = [f for f in range(1, 7) if counts[f]]
            if len(faces) == 6:
                offer(counts, 1500)              # the straight
            if sorted(counts[1:]) == [0, 0, 0, 2, 2, 2]:
                offer(counts, 1500)              # three pairs
            trips = [f for f in faces if counts[f] == 3]
            if len(trips) == 2 and len(faces) == 2:
                offer(counts, 2500)              # two triplets
        for f in range(1, 7):
            if counts[f] >= 3:
                for n in range(3, counts[f] + 1):
                    consumed = [0] * 7
                    consumed[f] = n
                    offer(tuple(consumed), _kind_value(f, n))
            if f in (1, 5) and counts[f] >= 1:
                consumed = [0] * 7
                consumed[f] = 1
                offer(tuple(consumed), 100 if f == 1 else 50)
        memo[counts] = best
        return best

    return rec(tuple(_counts(dice)))


def best_keep(dice):
    """The strongest legal set-aside inside one roll: (score,
    kept_dice) or None when the roll farkles (nothing in it
    scores). Ties on score keep MORE dice (progress toward hot
    dice), then the lexicographically smaller selection, so the
    answer is deterministic."""
    best = None
    idx = range(len(dice))
    for r in range(1, len(dice) + 1):
        for combo in itertools.combinations(idx, r):
            kept = tuple(sorted(dice[i] for i in combo))
            s = score_selection(kept)
            if s is None:
                continue
            cand = (s, len(kept))
            if (best is None or cand > best[0]
                    or (cand == best[0] and kept < best[1])):
                best = (cand, kept)
    if best is None:
        return None
    return best[0][0], list(best[1])


def _is_submultiset(keep, roll):
    kc, rc = _counts(keep), _counts(roll)
    return all(kc[f] <= rc[f] for f in range(7))


# ------------------------------------------------------------ state ----

def _fresh_turn(seat):
    return {"seat": seat, "turn_total": 0, "dice_available": DICE,
            "kept": [], "roll": None, "phase": "await_roll"}


def _initial(players):
    return {
        "module": "farkle",
        "players": list(players),
        "accepted": {str(players[0]): True},
        "status": "pending",          # pending|active|finished|declined
        "scores": {str(p): 0 for p in players},
        "turn_seat": 0,
        "turn": None,
        "final_round": False,
        "final_trigger_seat": None,
        "winners": None,
        "roll_count": 0,
    }


def _player_or_error(state, actor):
    if actor not in state["players"]:
        raise FarkleError("not a player in this game")


def _advance(state, events):
    """End the current turn and seat the next player — or finish
    the game when the final round has run its course (the turn
    would return to the player who triggered it)."""
    n = len(state["players"])
    nxt = (state["turn_seat"] + 1) % n
    if state["final_round"] and nxt == state["final_trigger_seat"]:
        top = max(state["scores"].values())
        state["winners"] = [p for p in state["players"]
                            if state["scores"][str(p)] == top]
        state["status"] = "finished"
        state["turn"] = None
        events.append({"type": "game_finished",
                       "winners": state["winners"],
                       "scores": dict(state["scores"])})
        return
    state["turn_seat"] = nxt
    state["turn"] = _fresh_turn(nxt)
    events.append({"type": "turn_advanced", "seat": nxt,
                   "player": state["players"][nxt]})


def _roll(state, events, roller):
    """Roll the available dice for the seated player and settle
    the immediate consequence: a roll that scores moves the turn
    to await_decision; a roll that cannot score is a farkle — the
    turn total is lost and the turn ends on the spot."""
    turn = state["turn"]
    dice = roller(turn["dice_available"])
    state["roll_count"] += 1
    events.append({"type": "rolled", "seat": turn["seat"],
                   "player": state["players"][turn["seat"]],
                   "dice": list(dice), "roll_no": state["roll_count"]})
    if best_keep(dice) is None:
        events.append({"type": "farkle", "seat": turn["seat"],
                       "player": state["players"][turn["seat"]],
                       "lost": turn["turn_total"]})
        _advance(state, events)
        return
    turn["roll"] = list(dice)
    turn["phase"] = "await_decision"


def _validate_keep(state, action):
    """The set-aside named by a keep_roll / bank action: present,
    non-empty, drawn from the roll on the table, and fully
    scoring. Returns (keep_list, keep_score)."""
    turn = state["turn"]
    if not turn or turn["phase"] != "await_decision":
        raise FarkleError("there is no roll on the table to set"
                          " dice aside from")
    keep = action.get("keep")
    if (not isinstance(keep, list) or not keep
            or any(not isinstance(d, int) or isinstance(d, bool)
                   or d < 1 or d > 6 for d in keep)):
        raise FarkleError("name the dice to set aside, as a list"
                          " of die values")
    if not _is_submultiset(keep, turn["roll"]):
        raise FarkleError("those dice are not in the roll")
    s = score_selection(keep)
    if s is None:
        raise FarkleError("every die you set aside must score")
    return sorted(keep), s


def _apply_keep(state, events, action):
    """Set the named dice aside into the turn total. Returns the
    dice remaining to roll (6 on hot dice — the turn total is
    carried and a fresh set is rolled)."""
    turn = state["turn"]
    keep, s = _validate_keep(state, action)
    turn["turn_total"] += s
    turn["kept"] = sorted(turn["kept"] + keep)
    remaining = turn["dice_available"] - len(keep)
    events.append({"type": "kept", "seat": turn["seat"],
                   "player": state["players"][turn["seat"]],
                   "dice": keep, "points": s,
                   "turn_total": turn["turn_total"]})
    if remaining == 0:
        events.append({"type": "hot_dice", "seat": turn["seat"],
                       "player": state["players"][turn["seat"]],
                       "turn_total": turn["turn_total"]})
        remaining = DICE
    turn["dice_available"] = remaining
    turn["roll"] = None
    turn["phase"] = "await_roll"
    return remaining


# ----------------------------------------------------------- actions ---

def apply_action(state, actor, action, roller):
    """One step of the game. `state` is the current state dict (or
    None for the create action), `actor` the acting player's id,
    `action` a dict with a "type", `roller` the core's dice
    service. Returns (new_state, events); raises FarkleError on a
    refused action, leaving the caller's state untouched (the
    input is never mutated)."""
    if not isinstance(action, dict) or "type" not in action:
        raise FarkleError("an action names its type")
    atype = action["type"]

    if atype == "create":
        if state is not None:
            raise FarkleError("this game already exists")
        players = action.get("players")
        if (not isinstance(players, list)
                or not MIN_PLAYERS <= len(players) <= MAX_PLAYERS
                or len(set(players)) != len(players)):
            raise FarkleError("a Farkle game seats 2 to 4 players,"
                              " each once")
        if actor != players[0]:
            raise FarkleError("the creator sits first")
        return _initial(players), [{"type": "created",
                                    "players": list(players)}]

    if state is None:
        raise FarkleError("this game does not exist")
    state = copy.deepcopy(state)
    events = []
    _player_or_error(state, actor)

    if atype == "accept":
        if state["status"] != "pending":
            raise FarkleError("this invitation is no longer waiting")
        if state["accepted"].get(str(actor)):
            raise FarkleError("you have already accepted")
        state["accepted"][str(actor)] = True
        events.append({"type": "accepted", "player": actor})
        if all(state["accepted"].get(str(p)) for p in state["players"]):
            state["status"] = "active"
            state["turn"] = _fresh_turn(0)
            events.append({"type": "game_started",
                           "first_player": state["players"][0]})
        return state, events

    if atype == "decline":
        if state["status"] != "pending":
            raise FarkleError("this invitation is no longer waiting")
        if actor == state["players"][0]:
            raise FarkleError("the creator cannot decline their own"
                              " invitation — cancel is a later verb")
        state["status"] = "declined"
        events.append({"type": "declined", "player": actor})
        return state, events

    # Everything below is play, and play belongs to the seated
    # player of an active game.
    if state["status"] != "active":
        raise FarkleError("this game is not in play")
    turn = state["turn"]
    if state["players"][turn["seat"]] != actor:
        raise FarkleError("it is not your turn")

    if atype == "roll":
        if turn["phase"] != "await_roll":
            raise FarkleError("set dice aside from the roll on the"
                              " table first — keep_roll or bank")
        _roll(state, events, roller)
        return state, events

    if atype == "keep_roll":
        _apply_keep(state, events, action)
        _roll(state, events, roller)
        return state, events

    if atype == "bank":
        keep, s = _validate_keep(state, action)
        turn["turn_total"] += s
        turn["kept"] = sorted(turn["kept"] + keep)
        events.append({"type": "kept", "seat": turn["seat"],
                       "player": actor, "dice": keep, "points": s,
                       "turn_total": turn["turn_total"]})
        banked = turn["turn_total"]
        state["scores"][str(actor)] += banked
        events.append({"type": "banked", "seat": turn["seat"],
                       "player": actor, "points": banked,
                       "score": state["scores"][str(actor)]})
        if (not state["final_round"]
                and state["scores"][str(actor)] >= TARGET):
            state["final_round"] = True
            state["final_trigger_seat"] = turn["seat"]
            events.append({"type": "final_round", "seat": turn["seat"],
                           "player": actor,
                           "score": state["scores"][str(actor)]})
        _advance(state, events)
        return state, events

    raise FarkleError("unknown Farkle action")


# -------------------------------------------------------------- view ---

def legal_actions(state, viewer_id):
    """The verbs open to one viewer in this state — the list both
    doors render from, so web and lean can never disagree about
    what a player may do."""
    if viewer_id not in state["players"]:
        return []
    if state["status"] == "pending":
        if state["accepted"].get(str(viewer_id)):
            return []
        return ["accept", "decline"] if viewer_id != state["players"][0] \
            else []
    if state["status"] != "active":
        return []
    turn = state["turn"]
    if state["players"][turn["seat"]] != viewer_id:
        return []
    if turn["phase"] == "await_roll":
        return ["roll"]
    return ["keep_roll", "bank"]


def view(state, viewer_id):
    """The redacted state the core may serialize for one viewer.
    Farkle keeps no secrets at the table — every die is public —
    so the view is the state, minus nothing; the discipline is
    that the core ships THIS and only this, never the raw stored
    record (which, in the core's keeping, includes the seed —
    a thing this engine never holds)."""
    turn = state["turn"]
    return {
        "module": "farkle",
        "status": state["status"],
        "players": list(state["players"]),
        "accepted": dict(state["accepted"]),
        "scores": dict(state["scores"]),
        "target": TARGET,
        "final_round": state["final_round"],
        "turn": (None if turn is None else {
            "seat": turn["seat"],
            "player": state["players"][turn["seat"]],
            "turn_total": turn["turn_total"],
            "dice_available": turn["dice_available"],
            "kept": list(turn["kept"]),
            "roll": (list(turn["roll"]) if turn["roll"] else None),
            "phase": turn["phase"],
            "best_keep": (best_keep(turn["roll"])
                          if turn["roll"] else None),
        }),
        "winners": state["winners"],
        "roll_count": state["roll_count"],
        "you_are_seat": (state["players"].index(viewer_id)
                         if viewer_id in state["players"] else None),
        "legal_actions": legal_actions(state, viewer_id),
    }
