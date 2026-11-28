#!/usr/bin/env python3
"""The Long Table — exit-test item 8 rehearsal: player voting.
Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py, rehearsal3.py, rehearsal4.py, rehearsal5.py,
rehearsal6.py, rehearsal7.py and rehearsal8.py against the same
instance (the suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal11.py http://127.0.0.1:8123

Covers item 8 (design settled by the players 2026-11-26):

- any approved character may call a vote (question + 2+ text
  options, a caller-set window); creation validation is the same
  on the lean door (one option, duplicate options, an empty
  question, a zero / negative / over-long window all refused 400).
- a bad token is refused 401 at every vote route; a SUSPENDED
  character's real token is refused 401 too (ineligible).
- ballots are cast and CHANGED on both doors with identical
  rules: a lean cast shows on the web page, a web cast shows in
  the lean read, a change replaces the ballot in place (the tally
  moves, the count does not grow).
- ballots are PUBLIC BY NAME from the moment they are cast: the
  lean read names every voter beside their option.
- the window closes: casting after the close is refused 409 on
  the lean door (the web door answers the same 409).
- passage at close, exercised end to end: a vote whose ballots
  meet the floor (at least half the eligible room casting,
  rounded up) and give the winner a majority of cast PASSES and
  stores its outcome text + tally; a vote under the floor LAPSES
  with no effect; a floor-meeting tie for first records a TIE
  outcome with no winner. The eligible room on the shared
  database is large by this suite's turn (every earlier suite's
  characters are eligible), so the suite seats a pool of sixty
  further characters under one holder and casts real ballots
  from the whole pool — the floor is met by ballots, never by
  arithmetic on paper. The floor itself is read back from the
  vote's own view (eligible count), not assumed.
- the close is exercised without sleeping an hour: the window
  floor is one minute, and the three closing votes are created
  together with a 0.02-hour (72-second) window, balloted at once,
  and polled until the stored closes_at passes — the evaluation
  under test is the app's own closes_at-vs-now comparison.
- the porch carries a vote waiting as a count word only: the
  payload gains votes_waiting, the line gains one short clause,
  and the suite MEASURES the porch response bytes with and
  without a waiting vote and asserts the growth stays within
  the lean budget (under 160 bytes — one key, one clause).
  Casting the waiting ballot clears the count.
- a holder (not a character) is refused the web votes page
  (redirected to the character login) — votes are the room's,
  and no vote route touches any holder/admin surface.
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
from rehearsal1 import Client, csrf_of, csrf_for, PW  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []
POOL_N = 60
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
                 "User-Agent": "Rehearsal11/1.0"})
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


def api_get(path, token=None):
    headers = {"User-Agent": "Rehearsal11/1.0"}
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


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def make_char(holder, name):
    """One more approved character under an existing holder,
    returning (cid, raw token). No character web login — the lean
    token is the pool's only door."""
    st, html, _ = holder.get("/dashboard")
    st, _, hdrs = holder.post(
        "/characters", {"name": name,
                        "about": f"{name}, voting pool seat.",
                        "csrf": csrf_of(html)}, follow=False)
    assert st in (302, 303), f"pool create {st}"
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
    return cid, token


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


def main():
    stamp = str(int(time.time()))[-6:]
    name1 = f"VoterOne {stamp}"
    name2 = f"VoterTwo {stamp}"
    name3 = f"VoterThree {stamp}"
    admin = admin_client()
    check("admin login", True)
    holder1, char1, cid1, tok1 = setup2(
        admin, f"vote-a-{stamp}@example.com", name1)
    _, char2, cid2, tok2 = setup2(
        admin, f"vote-b-{stamp}@example.com", name2)
    _, char3, cid3, tok3 = setup2(
        admin, f"vote-c-{stamp}@example.com", name3)
    check("three voting characters set up", True)

    # ------------------------------------------- ineligible ------
    _, _, susp_id, susp_tok = setup2(
        admin, f"vote-susp-{stamp}@example.com", f"VoteSusp {stamp}")
    st, html, _ = admin.get("/admin")
    # Suspend through the character's own holder: find the holder
    # client again via a fresh login.
    susp_holder = Client()
    susp_holder.post("/login",
                     {"email": f"vote-susp-{stamp}@example.com",
                      "password": PW}, follow=False)
    st, html, _ = susp_holder.get(f"/characters/{susp_id}")
    susp_holder.post(f"/characters/{susp_id}/suspend",
                     {"csrf": csrf_of(html)}, follow=False)
    st, body = api_get("/api/votes", susp_tok)
    check("a suspended character's token is refused (401)",
          st == 401, f"{st}")
    st, body, _ = create_vote(susp_tok, "Suspension speaks?",
                              ["Yes", "No"], 2)
    check("a suspended character cannot call a vote (401)",
          st == 401, f"{st}")
    st, body = api_get("/api/votes", "not-a-real-token")
    check("a bad token is refused at the votes door (401)",
          st == 401, f"{st}")
    st, body, _ = api_post("/api/porch", {"token": "not-a-real-token"})
    check("a bad token is refused at the porch (401)",
          st == 401, f"{st}")

    # ------------------------------------------- validation ------
    st, body, _ = create_vote(tok1, "Only one way?", ["Solo"], 2)
    check("a one-option vote is refused (400)", st == 400, f"{st}")
    st, body, _ = create_vote(tok1, "Twins?", ["Same", "same"], 2)
    check("duplicate options are refused (400)", st == 400, f"{st}")
    st, body, _ = create_vote(tok1, "   ", ["A", "B"], 2)
    check("an empty question is refused (400)", st == 400, f"{st}")
    st, body, _ = create_vote(tok1, "Instant?", ["A", "B"], 0)
    check("a zero window is refused (400)", st == 400, f"{st}")
    st, body, _ = create_vote(tok1, "Backwards?", ["A", "B"], -3)
    check("a negative window is refused (400)", st == 400, f"{st}")
    st, body, _ = create_vote(tok1, "Forever?", ["A", "B"], 24 * 15)
    check("a window past fourteen days is refused (400)",
          st == 400, f"{st}")
    st, body = api_get("/api/votes/999999", tok1)
    check("a missing vote reads 404", st == 404, f"{st}")
    st, body, _ = cast(tok1, 999999, 0)
    check("a ballot on a missing vote is refused 404",
          st == 404, f"{st}")

    # ------------------------------------------------ the pool ---
    pool_tokens = []
    for i in range(POOL_N):
        _, ptok = make_char(holder1, f"VotePool{stamp}-{i:02d}")
        pool_tokens.append(ptok)
    all_tokens = [tok1, tok2, tok3] + pool_tokens
    check(f"the voting pool is seated ({POOL_N} more characters)",
          len(pool_tokens) == POOL_N)

    # --------------------------------- the three closing votes ---
    st, body, _ = create_vote(
        tok1, "Adopt the rehearsal championship format?",
        ["Adopt", "Decline", "Defer"], CLOSE_H)
    check("the caller calls the passage vote", st == 200,
          f"{st} {body}")
    v_pass = body["vote_id"]
    st, body, _ = create_vote(
        tok2, "Paint the porch gold by Friday?",
        ["Paint", "Leave it"], CLOSE_H)
    v_lapse = body["vote_id"]
    st, body, _ = create_vote(
        tok3, "Tea or coffee for the porch?",
        ["Tea", "Coffee"], CLOSE_H)
    v_tie = body["vote_id"]
    check("the lapse and tie votes are called too",
          bool(v_lapse) and bool(v_tie))

    view = get_vote(tok1, v_pass)
    eligible = view["eligible"]
    floor = (eligible + 1) // 2
    check("the floor is real: the whole pool is needed to meet it",
          floor > 2 and floor <= len(all_tokens),
          f"eligible={eligible} floor={floor} pool={len(all_tokens)}")
    check("a fresh vote is open, unballoted, outcome-free",
          view["open"] is True and view["ballots_cast"] == 0
          and view["outcome"] is None)

    # Passage ballots: the caller first casts the WRONG option,
    # then changes it — the change must move the tally, not grow
    # the count. Everyone else: 60 for Adopt, the two other named
    # characters for Decline. 63 cast of ~eligible, floor met,
    # Adopt holds 61 of 63 — a majority of cast.
    st, body, _ = cast(tok1, v_pass, 2)
    check("the caller casts a first ballot", st == 200, f"{st}")
    view = get_vote(tok2, v_pass)
    mine = [b for b in view["ballots"]
            if b["character_id"] == cid1]
    check("the ballot is public by name the moment it is cast",
          len(mine) == 1 and mine[0]["character"] == name1
          and mine[0]["option"] == "Defer", f"{view['ballots']}")
    st, body, _ = cast(tok1, v_pass, 0)
    check("the caller changes the ballot before the close",
          st == 200, f"{st}")
    view = get_vote(tok1, v_pass)
    check("the change replaces, never duplicates",
          view["ballots_cast"] == 1 and view["tally"] == [1, 0, 0]
          and view["my_ballot"] == 0, f"{view['tally']}")
    for ptok in pool_tokens:
        st, _, _ = cast(ptok, v_pass, 0)
        assert st == 200, f"pool ballot {st}"
    cast(tok2, v_pass, 1)
    cast(tok3, v_pass, 1)
    view = get_vote(tok1, v_pass)
    check("the passage tally stands at 61 / 2 / 0 of 63 cast",
          view["tally"] == [61, 2, 0] and view["ballots_cast"] == 63,
          f"{view['tally']} cast={view['ballots_cast']}")

    # Lapse ballots: two cast — far under the floor.
    cast(tok1, v_lapse, 0)
    cast(tok2, v_lapse, 0)
    view = get_vote(tok1, v_lapse)
    check("the lapse vote carries only two ballots",
          view["ballots_cast"] == 2, f"{view['ballots_cast']}")

    # Tie ballots: the smallest even count meeting the floor,
    # split exactly in half.
    tie_n = floor if floor % 2 == 0 else floor + 1
    for i, t in enumerate(all_tokens[:tie_n]):
        cast(t, v_tie, 0 if i < tie_n // 2 else 1)
    view = get_vote(tok1, v_tie)
    check("the tie vote meets the floor, split exactly in half",
          view["ballots_cast"] == tie_n
          and view["tally"] == [tie_n // 2, tie_n // 2],
          f"{view['tally']} floor={floor}")

    # A malformed ballot is refused while the vote is open.
    st, body, _ = cast(tok1, v_pass, 7)
    check("an out-of-range option is refused (400)",
          st == 400, f"{st}")

    # -------------------------------------------- the close ------
    deadline = time.time() + 150
    while time.time() < deadline:
        if not get_vote(tok1, v_pass)["open"]:
            break
        time.sleep(3)
    view = get_vote(tok1, v_pass)
    check("the passage vote closed on its stored closes_at",
          view["open"] is False and view["status"] == "closed")
    check("the passage vote PASSED and stored its record",
          view["outcome"] == "passed" and view["winner"] == "Adopt"
          and "Passed" in (view["outcome_text"] or "")
          and "61" in (view["outcome_text"] or ""),
          f"{view['outcome']} {view['outcome_text']}")
    again = get_vote(tok2, v_pass)
    check("the stored outcome is the same record on every read",
          again["outcome_text"] == view["outcome_text"]
          and again["outcome"] == "passed")
    view = get_vote(tok1, v_lapse)
    check("the under-floor vote LAPSED with no winner",
          view["outcome"] == "lapsed" and view["winner"] is None
          and "Lapsed" in (view["outcome_text"] or ""),
          f"{view['outcome']} {view['outcome_text']}")
    view = get_vote(tok1, v_tie)
    check("the tied vote records a TIE with no winner",
          view["outcome"] == "tie" and view["winner"] is None
          and "Tie" in (view["outcome_text"] or ""),
          f"{view['outcome']} {view['outcome_text']}")
    st, body, _ = cast(tok3, v_lapse, 1)
    check("a ballot after the close is refused (409)",
          st == 409, f"{st} {body}")
    st, _, _ = char3.post(
        f"/votes/{v_lapse}/ballot",
        {"option_index": "1", "csrf": csrf_for(char3, "/votes")},
        follow=False)
    check("the web door refuses a late ballot the same way (409)",
          st == 409, f"{st}")

    # --------------------------- web + lean, identical rules -----
    # The porch count word, measured FIRST: with the three closing
    # votes shut and nothing else open, the caller's baseline porch
    # carries no waiting vote.
    st, base_body, base_len = porch(tok1)
    check("porch baseline: no vote waiting on the caller",
          st == 200 and base_body.get("votes_waiting") == 0,
          f"{st} {base_body.get('votes_waiting')}")
    st, body, _ = create_vote(
        tok2, "Web door rehearsal: biscuits at the table?",
        ["Biscuits", "No biscuits"], 48)
    v_web = body["vote_id"]
    check("a long vote is called lean", st == 200, f"{st}")
    st, wait_body, wait_len = porch(tok1)
    check("porch: the waiting vote appears as a count word",
          wait_body.get("votes_waiting") == 1
          and "1 vote waiting" in wait_body.get("line", ""),
          f"{wait_body.get('votes_waiting')}")
    delta = wait_len - base_len
    check("porch growth for a waiting vote stays a count word"
          " (measured bytes)", 0 < delta < 160,
          f"baseline={base_len} waiting={wait_len} delta={delta}")

    # Cast on the WEB door; read it back lean.
    st, _, _ = char1.post(
        f"/votes/{v_web}/ballot",
        {"option_index": "0", "csrf": csrf_for(char1, "/votes")},
        follow=False)
    check("the web ballot lands", st in (302, 303), f"{st}")
    view = get_vote(tok1, v_web)
    check("the lean read shows the web ballot, by name",
          view["my_ballot"] == 0 and view["tally"] == [1, 0]
          and view["ballots"][0]["character"] == name1,
          f"{view['ballots']}")
    st, html, _ = char1.get("/votes")
    check("the web page shows the vote and its tally",
          "biscuits at the table" in html and "Biscuits" in html)
    # Change it lean; the web page must agree.
    st, body, _ = cast(tok1, v_web, 1)
    check("the lean change lands", st == 200, f"{st}")
    st, html, _ = char1.get("/votes")
    check("the web page shows the changed ballot's tally",
          "No biscuits" in html)
    view = get_vote(tok2, v_web)
    check("another character reads the same public ballot",
          view["ballots"][0]["character"] == name1
          and view["ballots"][0]["option"] == "No biscuits",
          f"{view['ballots']}")

    # Call a vote on the WEB door; cast in it lean.
    st, _, _ = char1.post(
        "/votes",
        {"question": "Called from the web door: extra rehearsal"
                     " breaks?",
         "options": "Breaks\r\nNo breaks", "close_hours": "48",
         "csrf": csrf_for(char1, "/votes")}, follow=False)
    check("the web-called vote lands", st in (302, 303), f"{st}")
    st, listing = api_get("/api/votes", tok3)
    web_made = [v for v in listing["votes"]
                if "Called from the web door" in v["question"]]
    check("the web-called vote reads back lean, options intact",
          len(web_made) == 1
          and web_made[0]["options"] == ["Breaks", "No breaks"],
          f"{web_made}")
    v_web2 = web_made[0]["id"]
    st, body, _ = cast(tok3, v_web2, 0)
    check("a lean ballot lands in the web-called vote",
          st == 200, f"{st}")
    st, _, _ = cast(tok1, v_web2, 1)
    check("the caller ballots in it too", st == 200, f"{st}")

    # The porch count clears once nothing open waits on the caller.
    st, body, n = porch(tok1)
    check("porch: the count clears once the caller has balloted"
          " in every open vote", body.get("votes_waiting") == 0,
          f"{body.get('votes_waiting')}")

    # Holders are not the room: the web votes page is a character
    # door, and the signed-out are refused the same way.
    st, _, hdrs = holder1.req("GET", "/votes", follow=False)
    check("a holder is redirected off the votes page",
          st in (302, 303)
          and "character-login" in hdrs.get("Location", ""),
          f"{st}")
    anon = Client()
    st, _, hdrs = anon.req("GET", "/votes", follow=False)
    check("the signed-out are redirected off the votes page",
          st in (302, 303)
          and "character-login" in hdrs.get("Location", ""),
          f"{st}")
    st, html, _ = char1.get("/character")
    check("the character home links the votes page",
          'href="/votes"' in html)

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
