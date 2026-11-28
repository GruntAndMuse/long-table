#!/usr/bin/env python3
"""The Long Table — exit-test item 32 rehearsal: a vote closes
the moment every eligible ballot is in ("24 hours OR everybody
voted" — owner stipulation 2026-11-27 17:31 PST). Test data only.

STANDALONE suite: it runs against its OWN fresh instance (its
own fresh database), never the shared sequence database — full
turnout is only reachable where the suite seats the whole
eligible room itself. It seats exactly four approved characters
(eligible = 4, floor = 2) and covers:

  (e) vote 2's exact shape — 4 eligible, 4 cast, unanimous,
      24h window: the vote closes ON the fourth ballot, the
      stored outcome already riding the completing cast's own
      response, ~24h before the called window ends.
  (d) one ballot short of full turnout the same vote stays
      open, outcome-free, its closes_at unmoved, seconds later
      and on re-read — no timer, no premature close.
  (a) a split decision (3 of 4 for one option) reaching full
      turnout closes immediately with the correct stored
      outcome — passed, the right winner, the right tally —
      and the stored record reads identically on every read.
  (b) the vote's machinery-visible effect — its stored outcome
      record — fires AT the early close: the porch's
      votes_waiting count drops for the last-outstanding
      character the moment the completing ballot lands (it
      keys off closes_at, which the early close moves), the
      lean list read shows the outcome room-wide, and the web
      votes page shows the outcome text, all inside the
      called window. (Votes are record-only by construction —
      app.py's own statement — so the stored outcome IS the
      action a vote carries; item 31's title-match question is
      a production read, not a rehearsal fixture.)
  locks: a ballot CHANGE after the completing ballot is
      refused 409 (the vote locked at full turnout — the
      owner's stipulation as stated); an out-of-range option
      on the closed vote is still refused 400 (the error
      order a window-closed vote has always had).
  (c) partial turnout is untouched: a 1-of-4 vote on a
      72-second window stays open past its last cast and
      closes on the window with the window-close outcome
      (lapsed, under the floor). With --partial-only against
      a second fresh instance (the pre-item-32 baseline tree)
      the same scenario writes a normalized view JSON; the
      runner diffs the two — the partial-turnout window close
      must be byte-identical to the old build's.
  growth: after the early closes, a fifth character joins
      (eligible 4 -> 5): the closed votes stay closed with
      their stored outcomes (the close is one-way), the
      newcomer's porch shows no vote waiting on her from
      them, and her ballot in one is refused 409.

Usage:
  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal15.py http://127.0.0.1:8301
  ... rehearsal15.py http://127.0.0.1:8302 --partial-only

The normalized partial view is written to $LT_R15_OUT when set.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
PARTIAL_ONLY = "--partial-only" in sys.argv
sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers)
from rehearsal1 import Client, csrf_of, PW  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []
CLOSE_H = 0.02  # 72 seconds — above the one-minute window floor


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def api_post(path, payload):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json",
                 "User-Agent": "Rehearsal15/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, json.loads(raw.decode())
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode())
        except Exception:
            return e.code, {"raw": raw.decode()}


def api_get(path, token=None):
    headers = {"User-Agent": "Rehearsal15/1.0"}
    if token:
        headers["X-Character-Token"] = token
    req = urllib.request.Request(BASE + path, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def porch(token):
    return api_post("/api/porch", {"token": token})


def create_vote(token, question, options, hours):
    return api_post("/api/votes", {"token": token,
                                   "question": question,
                                   "options": options,
                                   "close_hours": hours})


def cast(token, vid, idx):
    return api_post(f"/api/votes/{vid}/ballot",
                    {"token": token, "option_index": idx})


def get_vote(token, vid):
    st, body = api_get(f"/api/votes/{vid}", token)
    assert st == 200, f"get vote {st} {body}"
    return body["vote"]


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def seat_four(admin):
    """Exactly four approved characters — the whole room."""
    seats = []
    for i, name in enumerate(
            ["R15 One", "R15 Two", "R15 Three", "R15 Four"]):
        seats.append(setup2(admin, f"r15-{i}@example.com", name))
    return seats  # [(holder, char_client, cid, token), ...]


def partial_scenario(toks):
    """(c): a 1-of-4 vote on a 72-second window. Returns the
    closed vote's view, normalized for cross-build diffing."""
    st, body = create_vote(
        toks[0], "Rehearsal 15 partial: keep the porch light?",
        ["Keep", "Drop"], CLOSE_H)
    assert st == 200, f"partial create {st} {body}"
    vid = body["vote_id"]
    st, _ = cast(toks[0], vid, 0)
    assert st == 200, f"partial cast {st}"
    view = get_vote(toks[0], vid)
    assert view["open"] is True and view["ballots_cast"] == 1, \
        f"partial vote open at one cast: {view}"
    deadline = time.time() + 150
    while time.time() < deadline:
        view = get_vote(toks[0], vid)
        if not view["open"]:
            break
        time.sleep(3)
    assert view["open"] is False, "partial vote never closed"
    norm = {k: view[k] for k in (
        "question", "options", "open", "status", "tally",
        "ballots_cast", "eligible", "outcome", "winner",
        "outcome_text")}
    norm["ballots"] = [
        {k: b[k] for k in ("character", "option_index", "option")}
        for b in view["ballots"]]
    return view, norm


def main():
    admin = admin_client()
    check("admin login", True)
    seats = seat_four(admin)
    toks = [s[3] for s in seats]
    chars = [s[1] for s in seats]
    check("the whole room is seated (four approved characters)",
          len(toks) == 4)

    if PARTIAL_ONLY:
        view, norm = partial_scenario(toks)
        check("partial: the under-floor vote LAPSED at the"
              " window with no winner",
              view["outcome"] == "lapsed"
              and view["winner"] is None
              and (view["outcome_text"] or "").startswith(
                  "Lapsed — 1 of 4 eligible cast a ballot;"
                  " the floor is 2."),
              f"{view['outcome_text']}")
        out = os.environ.get("LT_R15_OUT")
        if out:
            with open(out, "w") as f:
                json.dump(norm, f, indent=1, sort_keys=True)
        print(f"\n{len(FAILURES)} FAILURES" if FAILURES
              else "\nALL PASS")
        return 1 if FAILURES else 0

    # ---------------- (e) + (d): vote 2's exact shape ----------
    st, body = create_vote(
        toks[0],
        "Rehearsal 15: title-match seating — who defends?",
        ["The challenger defends", "The season winner defends"],
        24)
    check("(e) the vote-2-shaped vote is called (4 eligible,"
          " 24h window)", st == 200, f"{st}")
    v_e = body["vote_id"]
    view = get_vote(toks[0], v_e)
    window_end = view["closes_at"]
    check("(e) the room is exactly four eligible, floor two",
          view["eligible"] == 4, f"eligible={view['eligible']}")
    for t in toks[:3]:
        st, _ = cast(t, v_e, 1)
        assert st == 200, f"ballot {st}"
    view = get_vote(toks[3], v_e)
    check("(d) one ballot short of full turnout the vote stays"
          " open and outcome-free",
          view["open"] is True and view["outcome"] is None
          and view["ballots_cast"] == 3,
          f"cast={view['ballots_cast']} open={view['open']}")
    check("(d) ... and its closes_at is the called window end,"
          " unmoved", view["closes_at"] == window_end,
          f"{view['closes_at']} vs {window_end}")
    time.sleep(2)
    view = get_vote(toks[3], v_e)
    check("(d) ... and it is still open seconds later (no timer"
          " closes it)", view["open"] is True)
    st, pbody = porch(toks[3])
    check("(b) before the completing ballot the porch counts"
          " the vote as waiting on the last-outstanding"
          " character", pbody.get("votes_waiting") == 1
          and "1 vote waiting" in pbody.get("line", ""),
          f"{pbody.get('votes_waiting')}")
    st, body = cast(toks[3], v_e, 1)
    check("(e) the completing (fourth) ballot is accepted",
          st == 200, f"{st}")
    view = body["vote"]
    check("(e) the vote closes ON the fourth ballot — the"
          " completing cast's own answer already shows it"
          " closed with the outcome stored",
          view["open"] is False and view["status"] == "closed"
          and view["outcome"] == "passed"
          and view["winner"] == "The season winner defends"
          and "4 of 4 cast" in (view["outcome_text"] or ""),
          f"{view['outcome']} {view['outcome_text']}")
    check("(e) the close is early: the stored outcome exists"
          " while the called 24h window still has ~a day to"
          " run", view["closes_at"] < window_end,
          f"closed at {view['closes_at']}, window {window_end}")
    st, pbody = porch(toks[3])
    check("(b) the porch count drops at the early close (the"
          " last-outstanding character waits no more)",
          pbody.get("votes_waiting") == 0,
          f"{pbody.get('votes_waiting')}")
    st, body = cast(toks[0], v_e, 0)
    check("locked: a ballot CHANGE after the completing"
          " ballot is refused (409) — the vote locked at full"
          " turnout", st == 409, f"{st}")
    st, body = cast(toks[0], v_e, 7)
    check("locked: an out-of-range option on the closed vote"
          " is refused 400, the window-close error order",
          st == 400, f"{st}")

    # ---------------- (a): a split decision --------------------
    st, body = create_vote(
        toks[1], "Rehearsal 15: pick the porch banner",
        ["Alpha", "Beta", "Gamma"], 24)
    v_a = body["vote_id"]
    check("(a) the split-decision vote is called", st == 200,
          f"{st}")
    cast(toks[0], v_a, 0)
    cast(toks[1], v_a, 0)
    cast(toks[2], v_a, 1)
    view = get_vote(toks[0], v_a)
    check("(a) at three of four the split vote is still open",
          view["open"] is True and view["tally"] == [2, 1, 0])
    st, body = cast(toks[3], v_a, 0)
    view = body["vote"]
    check("(a) full turnout closes the split vote immediately"
          " with the correct stored outcome",
          view["open"] is False and view["outcome"] == "passed"
          and view["winner"] == "Alpha"
          and view["tally"] == [3, 1, 0]
          and "3 of 4 cast" in (view["outcome_text"] or ""),
          f"{view['outcome']} {view['outcome_text']}")
    again = get_vote(toks[2], v_a)
    check("(a) the stored outcome is the same record on every"
          " read", again["outcome_text"] == view["outcome_text"]
          and again["outcome"] == "passed")

    # ---------------- (b): the record fires room-wide ----------
    st, listing = api_get("/api/votes", toks[0])
    listed = [v for v in listing["votes"] if v["id"] == v_a]
    check("(b) the lean list read shows the early-closed"
          " vote's stored outcome room-wide, inside its called"
          " window", len(listed) == 1
          and listed[0]["outcome"] == "passed"
          and listed[0]["winner"] == "Alpha")
    st, html, _ = chars[0].get("/votes")
    check("(b) the web votes page shows the stored outcome at"
          " the early close", "Passed" in html
          and "Alpha" in html)

    # ---------------- (c): partial turnout ----------------------
    view, norm = partial_scenario(toks)
    check("(c) partial turnout closes on the window, not"
          " before: the under-floor vote LAPSED with the"
          " window-close record",
          view["outcome"] == "lapsed"
          and view["winner"] is None
          and (view["outcome_text"] or "").startswith(
              "Lapsed — 1 of 4 eligible cast a ballot;"
              " the floor is 2."),
          f"{view['outcome_text']}")
    out = os.environ.get("LT_R15_OUT")
    if out:
        with open(out, "w") as f:
            json.dump(norm, f, indent=1, sort_keys=True)

    # ---------------- growth: the close is one-way -------------
    _, _, cid5, tok5 = setup2(admin, "r15-4@example.com",
                              "R15 Five")
    view = get_vote(toks[0], v_e)
    check("growth: a fifth character joins (eligible 4 -> 5)"
          " and the turnout-closed vote stays closed, outcome"
          " intact", view["eligible"] == 5
          and view["open"] is False
          and view["outcome"] == "passed"
          and view["winner"] == "The season winner defends",
          f"eligible={view['eligible']} open={view['open']}")
    st, pbody = porch(tok5)
    check("growth: the newcomer's porch shows no vote waiting"
          " on her from the closed votes",
          pbody.get("votes_waiting") == 0,
          f"{pbody.get('votes_waiting')}")
    st, body = cast(tok5, v_e, 1)
    check("growth: the newcomer's ballot in the closed vote"
          " is refused (409)", st == 409, f"{st}")

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
