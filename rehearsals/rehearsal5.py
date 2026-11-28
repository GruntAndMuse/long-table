#!/usr/bin/env python3
"""The Long Table — Phase 2 item 7, upgrade 3 rehearsal. Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py, rehearsal3.py and rehearsal4.py against the same
instance (the suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal5.py http://127.0.0.1:8123

Covers upgrade 3 (the co-designer's list; the derivation settled with her
2026-11-22): the porch's suggested next-check time is the game's
own terms restated — last activity + the pace tier's window — with
the pace tier RECORDED AT GAME CREATION. Where no tier is
recorded, the suggestion is simply absent: no fallback statistic,
no invented cadence.

- recording, through every creation path: the web challenge form
  (an optional tier, part of the offer; "No set pace" is the
  default and records nothing), the lean challenge door (an
  optional pace_tier, an unknown one refused 400 at both doors),
  and an open-seat claim (the game inherits the seat post's tier).
- the present case, per live kind: a tiered game waiting as
  challenge_to_answer / your_move / draw_offer_to_answer /
  shelved_resuming carries pace_tier and next_check_at in the
  porch payload, next_check_at == last_activity + the tier's
  window exactly (Rapid 6h, Daily 24h, Weekly 7d — the only two
  inputs are the recorded tier and the game's last activity), and
  its line segment names the same instant as
  'next check <Pacific anchor>'.
- the absent cases, proven as carefully: an untiered game waiting
  (created through the new code with the field omitted — the
  pre-existing record shape) carries neither field and no line
  clause; a tiered game NOT waiting on the caller appears nowhere
  in their answer; a tiered game_ending carries neither field
  (no act of yours is pending in a finished game).
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = sys.argv[1].rstrip("/")
sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers, house pattern)
from rehearsal1 import Client, csrf_of, csrf_for, PW  # noqa: E402
from rehearsal1 import challenge, accept, play  # noqa: E402
from rehearsal2 import setup2  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILURES = []
WINDOWS = {"Rapid": timedelta(hours=6), "Daily": timedelta(hours=24),
           "Weekly": timedelta(days=7)}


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
                 "User-Agent": "Rehearsal5/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def pacific_anchor(dt_utc):
    """The line's freshness-anchor rendering, recomputed from the
    post-2007 US Pacific rules the app states — the rehearsal's
    independent copy, so the line's 'next check' instant is checked
    against the payload's next_check_at, not merely eyeballed."""
    def nth_sunday(year, month, n):
        first = datetime(year, month, 1, tzinfo=timezone.utc)
        first += timedelta(days=(6 - first.weekday()) % 7)
        return first + timedelta(weeks=n - 1)

    dst_start = nth_sunday(dt_utc.year, 3, 2) + timedelta(hours=10)
    dst_end = nth_sunday(dt_utc.year, 11, 1) + timedelta(hours=9)
    if dst_start <= dt_utc < dst_end:
        offset, abbr = timedelta(hours=-7), "PDT"
    else:
        offset, abbr = timedelta(hours=-8), "PST"
    local = dt_utc + offset
    hour12 = local.hour % 12 or 12
    ampm = "AM" if local.hour < 12 else "PM"
    return (f"{local:%A}, {local:%B} {local.day}, {local.year}, "
            f"{hour12}:{local.minute:02d}:{local.second:02d} {ampm} {abbr}")


def porch(token):
    st, body = api("/api/porch", {"token": token})
    assert st == 200, f"porch {st} {body}"
    return body


def entry_for(body, gid):
    for e in body.get("actionable", []):
        if e["game_id"] == gid:
            return e
    return None


def segment_for(line, gid):
    for seg in line.split("; "):
        if seg.startswith(f"Game {gid} ") or f"Game {gid} " in seg:
            return seg
    return ""


def tiered_ok(body, gid, tier):
    """The present case, in full: fields present, the suggestion is
    last_activity + the tier's window and nothing else, and the
    line segment names the same instant in the anchor's dress."""
    e = entry_for(body, gid)
    if not e:
        return False, "no entry"
    if e.get("pace_tier") != tier:
        return False, f"pace_tier={e.get('pace_tier')!r}"
    if "next_check_at" not in e:
        return False, "next_check_at absent"
    last = datetime.fromisoformat(e["last_activity"])
    nxt = datetime.fromisoformat(e["next_check_at"])
    if nxt - last != WINDOWS[tier]:
        return False, f"window {nxt - last} != {WINDOWS[tier]}"
    seg = segment_for(body["line"], gid)
    want = f", next check {pacific_anchor(nxt)}"
    if want not in seg:
        return False, f"line segment {seg!r} lacks {want!r}"
    return True, ""


def untiered_ok(body, gid):
    """The absent case: the entry waits, but carries neither field
    and its line segment names no next check."""
    e = entry_for(body, gid)
    if not e:
        return False, "no entry"
    if "pace_tier" in e or "next_check_at" in e:
        return False, f"fields present: {sorted(e)}"
    seg = segment_for(body["line"], gid)
    if "next check" in seg:
        return False, f"line segment {seg!r} names a next check"
    return True, ""


def challenge_tiered(creator, opponent_id, color, tier):
    st, html, _ = creator.get("/games/new")
    data = {"opponent": str(opponent_id), "color": color,
            "csrf": csrf_of(html)}
    if tier is not None:
        data["pace_tier"] = tier
    st, _, hdrs = creator.post("/games", data, follow=False)
    assert st in (302, 303), f"challenge create {st}"
    return int(re.search(r"/games/(\d+)",
                         hdrs.get("Location", "")).group(1))


def main():
    stamp = str(int(time.time()))[-6:]
    name_a, name_b = f"PaceOne {stamp}", f"PaceTwo {stamp}"
    admin = admin_client()
    check("admin login", True)
    _, cha, a_id, tok_a = setup2(
        admin, f"u3-a-{stamp}@example.com", name_a)
    _, chb, b_id, tok_b = setup2(
        admin, f"u3-b-{stamp}@example.com", name_b)
    check("two characters set up", True)

    # ------------------------------------------------ refusals ----
    st, body = api("/api/challenge",
                   {"token": tok_b, "opponent": a_id,
                    "pace_tier": "Hourly"})
    check("lean challenge refuses an unknown pace tier (400)",
          st == 400, f"{st} {body}")
    body_a = porch(tok_a)
    check("the refused lean challenge created nothing",
          entry_for(body_a, -1) is None
          and not any(e["kind"] == "challenge_to_answer"
                      for e in body_a["actionable"]),
          f"{body_a['actionable']}")
    st, html, _ = cha.get("/games/new")
    st, _, _ = cha.post("/games",
                        {"opponent": str(b_id), "color": "white",
                         "pace_tier": "Hourly", "csrf": csrf_of(html)},
                        follow=False)
    check("web challenge refuses an unknown pace tier (400)",
          st == 400, f"{st}")

    # --------------------------------------- web, tiered (Daily) --
    st, html, _ = cha.get("/games/new")
    check("the challenge form offers a pace tier, untiered by default",
          'name="pace_tier"' in html and "No set pace" in html)
    gid1 = challenge_tiered(cha, b_id, "white", "Daily")
    body_b = porch(tok_b)
    ok, why = tiered_ok(body_b, gid1, "Daily")
    check("tiered challenge waiting: suggestion = created + 24h,"
          " in payload and line", ok, why)
    e = entry_for(body_b, gid1)
    check("... and its kind is challenge_to_answer",
          bool(e) and e["kind"] == "challenge_to_answer", f"{e}")
    body_a = porch(tok_a)
    check("the challenger's own porch lists no suggestion for it",
          entry_for(body_a, gid1) is None, f"{body_a['actionable']}")
    st = accept(chb, gid1)
    check("the tiered challenge accepts", st in (302, 303), f"{st}")
    body_a = porch(tok_a)
    ok, why = tiered_ok(body_a, gid1, "Daily")
    check("accepted, no moves yet: your_move carries the suggestion"
          " off the creation time", ok, why)
    body_b = porch(tok_b)
    check("tiered game not waiting on the opponent: absent from"
          " their answer entirely", entry_for(body_b, gid1) is None,
          f"{body_b['actionable']}")
    st = play(cha, gid1, "e4")
    check("the first move lands", st in (302, 303), f"{st}")
    body_b = porch(tok_b)
    ok, why = tiered_ok(body_b, gid1, "Daily")
    check("after the move: the suggestion rides the move's time"
          " (last activity), not the creation", ok, why)
    e = entry_for(body_b, gid1)
    check("... with last_move e4 recorded beside it",
          bool(e) and e["last_move"] == "e4", f"{e}")

    # ------------------------------------- web, untiered control --
    gid2 = challenge(cha, b_id, "white")
    body_b = porch(tok_b)
    ok, why = untiered_ok(body_b, gid2)
    check("untiered challenge waiting: no field, no clause"
          " (the pre-existing record shape)", ok, why)
    st, body = api("/api/action",
                   {"token": tok_a, "game_id": gid2,
                    "action": "challenge_cancel"})
    check("the untiered control is cancelled away", st == 200,
          f"{st} {body}")

    # -------------------------------------- lean, tiered (Rapid) --
    st, body = api("/api/challenge",
                   {"token": tok_b, "opponent": name_a,
                    "color": "white", "pace_tier": "Rapid"})
    gid3 = body.get("game_id")
    check("lean challenge issues with a pace tier (by name)",
          st == 200 and bool(gid3), f"{st} {body}")
    body_a = porch(tok_a)
    ok, why = tiered_ok(body_a, gid3, "Rapid")
    check("tiered lean challenge waiting: suggestion = created + 6h",
          ok, why)
    st, body = api("/api/action",
                   {"token": tok_a, "game_id": gid3,
                    "action": "challenge_decline"})
    check("the Rapid challenge is declined away", st == 200,
          f"{st} {body}")

    # --------------------------- draw offer kind, tiered (Weekly) -
    st, body = api("/api/challenge",
                   {"token": tok_b, "opponent": a_id,
                    "color": "white", "pace_tier": "Weekly"})
    gid4 = body.get("game_id")
    check("a Weekly lean challenge issues", st == 200 and bool(gid4),
          f"{st} {body}")
    st, body = api("/api/action",
                   {"token": tok_a, "game_id": gid4,
                    "action": "challenge_accept"})
    check("... and accepts at the lean door", st == 200, f"{st} {body}")
    st, body = api("/api/move",
                   {"token": tok_b, "game_id": gid4, "move": "e4"})
    check("... and the first move lands at the lean door",
          st == 200, f"{st} {body}")
    st, body = api("/api/action",
                   {"token": tok_a, "game_id": gid4,
                    "action": "draw_offer"})
    check("... and a draw is offered", st == 200, f"{st} {body}")
    body_b = porch(tok_b)
    e = entry_for(body_b, gid4)
    check("the offered-to porch names it draw_offer_to_answer",
          bool(e) and e["kind"] == "draw_offer_to_answer", f"{e}")
    ok, why = tiered_ok(body_b, gid4, "Weekly")
    check("draw_offer_to_answer carries the suggestion (created + 7d"
          " off the last move)", ok, why)
    st, body = api("/api/action",
                   {"token": tok_b, "game_id": gid4,
                    "action": "draw_decline"})
    check("the offer is declined away", st == 200, f"{st} {body}")

    # --------------------------------- open seat inherits its tier -
    st, html, _ = chb.get("/seats")
    before = set(re.findall(r'action="/seats/(\d+)/claim"', html))
    st, html_a, _ = cha.get("/seats")
    st, _, _ = cha.post("/seats",
                        {"pace_tier": "Weekly", "color_pref": "white",
                         "note": "upgrade 3 rehearsal",
                         "csrf": csrf_of(html_a)}, follow=False)
    check("a Weekly seat posts", st in (302, 303), f"{st}")
    st, html, _ = chb.get("/seats")
    new = [s for s in re.findall(r'action="/seats/(\d+)/claim"', html)
           if s not in before]
    check("the posted seat is claimable", len(new) == 1, f"{new}")
    sid = int(new[0])
    st, _, hdrs = chb.post(f"/seats/{sid}/claim",
                           {"csrf": csrf_for(chb, "/seats")},
                           follow=False)
    gid5 = int(re.search(r"/games/(\d+)",
                         hdrs.get("Location", "")).group(1))
    check("the claim starts the game at once", st in (302, 303),
          f"{st}")
    body_a = porch(tok_a)
    ok, why = tiered_ok(body_a, gid5, "Weekly")
    check("the claimed game inherits the seat post's tier:"
          " your_move suggestion = created + 7d", ok, why)
    st, body = api("/api/action",
                   {"token": tok_a, "game_id": gid5,
                    "action": "shelve"})
    check("the seat game shelves", st == 200, f"{st} {body}")
    body_a = porch(tok_a)
    e = entry_for(body_a, gid5)
    check("shelved on your move names shelved_resuming",
          bool(e) and e["kind"] == "shelved_resuming", f"{e}")
    ok, why = tiered_ok(body_a, gid5, "Weekly")
    check("shelved_resuming carries the suggestion too", ok, why)

    # --------------------------- a tiered ending carries nothing --
    st, body = api("/api/action",
                   {"token": tok_b, "game_id": gid1,
                    "action": "resign"})
    check("the Daily game ends by resignation", st == 200,
          f"{st} {body}")
    body_a = porch(tok_a)
    e = entry_for(body_a, gid1)
    check("the ending reaches the opponent's porch as game_ending",
          bool(e) and e["kind"] == "game_ending"
          and e["result"] == "1-0", f"{e}")
    ok, why = untiered_ok(body_a, gid1)
    check("... and carries NO suggestion, though the game was tiered"
          " (no act of yours is pending in a finished game)", ok, why)

    # ------------------------------------------------ invariant ----
    for label, body_x in (("A", porch(tok_a)), ("B", porch(tok_b))):
        bad = [e["game_id"] for e in body_x["actionable"]
               if ("pace_tier" in e) != ("next_check_at" in e)
               or (e["kind"] == "game_ending" and "next_check_at" in e)]
        check(f"invariant on {label}'s final porch: fields ride"
              " together or not at all, endings never", not bad,
              f"{bad}")

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
