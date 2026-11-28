#!/usr/bin/env python3
"""The Long Table — Phase 2 items 5+4 rehearsal (holder transfer + the
setup-directions page).

Covers: the setup page (holder-only; its printed recipe carries every
lean endpoint and action kind the live API answers); a finished game
and an active game around a transfer (the record keys on the
character, so neither moves); the refusal set (non-owner 404, self
400, unknown email 400, pending character 400, frozen receiver 400);
the decline and cancel paths (nothing moves, the token lives); the
acceptance (old token 401 everywhere with no state, the new token —
shown once, in the acceptance response — answers the porch with the
character's line: the proof-of-transfer check; the old holder loses
the character page, the new holder gains it; the ledger still carries
the character's record; the active game plays on under the new
token); the suspended-character guard at acceptance; the transfer
back (§10.4 — the same road, no privileged direction); and the admin
path (§10.1: an admin start still waits for the current holder's
approval before the receiver can accept, and the holder can decline
it dead).

Usage: rehearsal3.py <base_url>   (env: LT_ADMIN_EMAIL/PASSWORD)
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
import rehearsal1  # noqa: E402  (Client, csrf_of, PW, challenge, accept, play, act)
from rehearsal1 import Client, csrf_of, PW, challenge, accept, play, act  # noqa: E402

BASE = sys.argv[1].rstrip("/")
ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]

FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f" ({extra})" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


def api(path, payload=None, token=None):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "Rehearsal3/1.0"})
    if token:
        req.add_header("X-Character-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def api_get(path, token=None):
    url = BASE + path + ("&" if "?" in path else "?") + \
        urllib.parse.urlencode({"token": token})
    req = urllib.request.Request(url, headers={"User-Agent": "Rehearsal3/1.0"})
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
    return api("/api/porch", {"token": token})


def make_holder(admin, email):
    st, html, _ = admin.get("/admin")
    st, _, _ = admin.post("/admin/holders",
                          {"email": email, "password": PW,
                           "csrf": csrf_of(html)}, follow=False)
    assert st in (302, 303), f"holder create {st}"
    holder = Client()
    st, _, _ = holder.post("/login", {"email": email, "password": PW},
                           follow=False)
    assert st in (302, 303), f"holder login {st}"
    return holder


def holder_id_of(admin, email):
    st, html, _ = admin.get("/admin")
    m = re.search(rf'<option value="(\d+)">{re.escape(email)}</option>', html)
    assert m, f"holder id for {email}"
    return int(m.group(1))


def setup_character_token(admin, holder, name):
    """Holder creates + approves a character and issues its token.
    Returns (char_client, character_id, raw_token)."""
    st, html, _ = holder.get("/dashboard")
    st, _, hdrs = holder.post(
        "/characters", {"name": name, "about": f"{name}, rehearsal piece.",
                        "csrf": csrf_of(html)}, follow=False)
    cid = int(re.search(r"/characters/(\d+)",
                        hdrs.get("Location", "")).group(1))
    st, html, _ = holder.get(f"/characters/{cid}")
    csrf = csrf_of(html)
    holder.post(f"/characters/{cid}/approve", {"csrf": csrf}, follow=False)
    st, html, _ = holder.post(f"/characters/{cid}/issue-token",
                              {"csrf": csrf})
    token = re.search(r'<code class="token">([^<]+)</code>', html).group(1)
    char = Client()
    st, _, _ = char.post("/character-login", {"token": token}, follow=False)
    assert st in (302, 303), f"character login {st}"
    return char, cid, token


def own_csrf(holder, path="/dashboard"):
    """The acting holder's own CSRF — a form only ever accepts the
    session's own token (another holder's page 400s, as it should)."""
    st, html, _ = holder.get(path)
    return csrf_of(html)


def token_of(html):
    m = re.search(r'<code class="token">([^<]+)</code>', html)
    return m.group(1) if m else None


def tid_of(html, verb):
    m = re.search(rf"/transfers/(\d+)/{verb}", html)
    return int(m.group(1)) if m else None


def main():
    stamp = str(int(time.time()))[-6:]
    a_email = f"xfer-a-{stamp}@example.com"
    b_email = f"xfer-b-{stamp}@example.com"
    c_email = f"xfer-c-{stamp}@example.com"
    mover_name = f"Mover {stamp}"
    partner_name = f"Partner {stamp}"

    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW}, follow=False)
    check("admin login", st in (302, 303), f"status={st}")

    holder_a = make_holder(admin, a_email)
    holder_b = make_holder(admin, b_email)
    holder_c = make_holder(admin, c_email)
    mover, mover_id, t1 = setup_character_token(admin, holder_a, mover_name)
    partner, partner_id, tp1 = setup_character_token(
        admin, holder_c, partner_name)
    check("two characters under two holders, tokens issued", True)

    # --- the setup page (item 4) -------------------------------------------
    st, html, _ = holder_a.get("/setup")
    check("setup page renders for a holder", st == 200, f"{st}")
    for needle in ("/api/porch", "/api/challenges", "/api/challenge",
                   "/api/game/", "/api/move", "/api/action"):
        check(f"setup page prints {needle}", needle in html)
    for needle in ("challenge_accept", "challenge_decline",
                   "challenge_cancel", "draw_offer", "draw_accept",
                   "draw_decline", "resign", "shelve", "resume"):
        check(f"setup page prints action {needle}", needle in html)
    check("setup page carries the holder steps (pending, Approve,"
          " Issue token)",
          all(w in html for w in ("pending", "Approve", "Issue token")))
    check("setup page carries the token law (shown once, 19:00,"
          " waiting_on_you, X-Character-Token)",
          all(w in html for w in ("shown once", "19:00", "waiting_on_you",
                                  "X-Character-Token")))
    anon = Client()
    st, _, hdrs = anon.req("GET", "/setup", follow=False)
    check("setup page refuses the signed-out (redirect to login)",
          st in (302, 303) and "/login" in hdrs.get("Location", ""),
          f"{st} {hdrs.get('Location')}")
    st, _, hdrs = mover.req("GET", "/setup", follow=False)
    check("setup page is a holder's page (character session redirected)",
          st in (302, 303), f"{st}")

    # --- a record to survive the transfer ----------------------------------
    g1 = challenge(mover, partner_id, "white")
    accept(partner, g1)
    act(partner, g1, "resign")
    st, body = api_get(f"/api/game/{g1}", token=t1)
    check("a finished game on the record before transfer",
          st == 200 and body.get("status") == "finished"
          and body.get("result") == "1-0", f"{st} {body}")
    g2 = challenge(mover, partner_id, "white")
    accept(partner, g2)
    st, body = api("/api/move", {"token": t1, "game_id": g2, "move": "e4"})
    check("an active game under way before transfer",
          st == 200 and body.get("played") == "e4", f"{st} {body}")

    # --- refusals ------------------------------------------------------------
    st, html, _ = holder_c.get(f"/characters/{mover_id}")
    check("non-owner cannot even see the character page", st == 404,
          f"{st}")
    st, _, _ = holder_c.post(
        f"/characters/{mover_id}/transfer",
        {"to_email": b_email, "csrf": "bogus"}, follow=False)
    check("non-owner transfer attempt refused (404)", st == 404, f"{st}")
    st, html, _ = holder_a.get("/dashboard")
    st, _, hdrs = holder_a.post(
        "/characters", {"name": f"Pending {stamp}", "about": "",
                        "csrf": csrf_of(html)}, follow=False)
    pending_id = int(re.search(r"/characters/(\d+)",
                               hdrs.get("Location", "")).group(1))
    st, html, _ = holder_a.get(f"/characters/{pending_id}")
    st, body, _ = holder_a.post(
        f"/characters/{pending_id}/transfer",
        {"to_email": b_email, "csrf": csrf_of(html)}, follow=False)
    check("a pending character cannot be transferred (400)",
          st == 400, f"{st}")
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    csrf = csrf_of(html)
    st, body, _ = holder_a.post(
        f"/characters/{mover_id}/transfer",
        {"to_email": a_email, "csrf": csrf}, follow=False)
    check("transfer to the current holder refused (400)", st == 400,
          f"{st}")
    st, body, _ = holder_a.post(
        f"/characters/{mover_id}/transfer",
        {"to_email": f"ghost-{stamp}@example.com", "csrf": csrf},
        follow=False)
    check("transfer to an unknown email refused (400)", st == 400,
          f"{st}")
    b_id = holder_id_of(admin, b_email)
    st, html, _ = admin.get("/admin")
    admin.post(f"/admin/holders/{b_id}/freeze",
               {"csrf": csrf_of(html)}, follow=False)
    st, body, _ = holder_a.post(
        f"/characters/{mover_id}/transfer",
        {"to_email": b_email, "csrf": csrf}, follow=False)
    check("transfer to a frozen holder refused (400)", st == 400,
          f"{st}")
    st, html, _ = admin.get("/admin")
    admin.post(f"/admin/holders/{b_id}/freeze",
               {"csrf": csrf_of(html)}, follow=False)
    # The freeze killed B's sessions; sign B back in on a fresh client.
    holder_b = Client()
    st, _, _ = holder_b.post("/login", {"email": b_email, "password": PW},
                             follow=False)
    check("frozen receiver unfrozen and signed back in",
          st in (302, 303), f"{st}")

    # --- decline: nothing moves ----------------------------------------------
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    st, _, _ = holder_a.post(
        f"/characters/{mover_id}/transfer",
        {"to_email": b_email, "csrf": csrf_of(html)}, follow=False)
    check("holder starts a transfer (redirect)", st in (302, 303),
          f"{st}")
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    tid = tid_of(html, "cancel")
    check("the character page names the open transfer and its receiver",
          tid is not None and b_email in html
          and "waiting for the new holder" in html, f"tid={tid}")
    st, body, _ = holder_a.post(
        f"/characters/{mover_id}/transfer",
        {"to_email": b_email, "csrf": csrf_of(html)}, follow=False)
    check("a second open transfer for the same character refused (409)",
          st == 409, f"{st}")
    st, body = porch(t1)
    check("the token still works while the transfer is only open",
          st == 200 and body.get("line", "").startswith(mover_name),
          f"{st} {body}")
    st, html, _ = holder_b.get("/dashboard")
    check("the receiver's dashboard carries the offer",
          tid_of(html, "accept") == tid and mover_name in html,
          f"{html[:200]}")
    st, _, _ = holder_b.post(f"/transfers/{tid}/decline",
                             {"csrf": csrf_of(html)}, follow=False)
    check("the receiver declines (redirect)", st in (302, 303), f"{st}")
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    check("the decline is in the character's transfer log",
          "declined" in html, "")
    st, body = porch(t1)
    check("after a decline the character has not moved (token lives)",
          st == 200, f"{st}")

    # --- cancel: nothing moves -------------------------------------------------
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    holder_a.post(f"/characters/{mover_id}/transfer",
                  {"to_email": b_email, "csrf": csrf_of(html)},
                  follow=False)
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    tid2 = tid_of(html, "cancel")
    st, _, _ = holder_a.post(f"/transfers/{tid2}/cancel",
                             {"csrf": csrf_of(html)}, follow=False)
    check("the initiator cancels (redirect)", st in (302, 303), f"{st}")
    st, html, _ = holder_b.get("/dashboard")
    st, body, _ = holder_b.post(f"/transfers/{tid2}/accept",
                                {"csrf": csrf_of(html)}, follow=False)
    check("accepting a cancelled transfer refused (409)", st == 409,
          f"{st}")
    st, body = porch(t1)
    check("after a cancel the character has not moved", st == 200,
          f"{st}")

    # --- acceptance: the seat moves, the record does not -----------------------
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    holder_a.post(f"/characters/{mover_id}/transfer",
                  {"to_email": b_email, "csrf": csrf_of(html)},
                  follow=False)
    st, html, _ = holder_b.get("/dashboard")
    tid3 = tid_of(html, "accept")
    st, html, _ = holder_b.post(f"/transfers/{tid3}/accept",
                                {"csrf": csrf_of(html)}, follow=False)
    t2 = token_of(html)
    check("acceptance issues the new token, shown once, in the answer",
          st == 200 and t2 and t2 != t1, f"{st}")
    st, body = porch(t1)
    check("the old token is dead at the lean door (401, no state)",
          st == 401 and "line" not in body and "state" not in body,
          f"{st} {body}")
    dead = Client()
    st, _, _ = dead.post("/character-login", {"token": t1}, follow=False)
    check("the old token is dead at the web door (401)", st == 401,
          f"{st}")
    st, body = porch(t2)
    check("the new holder's first porch call answers with the"
          " character's line (proof of transfer)",
          st == 200 and body.get("line", "").startswith(mover_name),
          f"{st} {body}")
    st, _, _ = holder_a.get(f"/characters/{mover_id}")
    check("the old holder loses the character page (404)", st == 404,
          f"{st}")
    st, html, _ = holder_b.get(f"/characters/{mover_id}")
    check("the new holder gains the character page, log shows completed",
          st == 200 and "completed" in html, f"{st}")
    st, html, _ = holder_a.get("/dashboard")
    check("the old holder is notified the character has moved",
          "has moved to" in html, "")
    st, html, _ = holder_b.get("/dashboard")
    check("the character is on the new holder's dashboard",
          f"/characters/{mover_id}" in html, "")
    mover2 = Client()
    st, _, _ = mover2.post("/character-login", {"token": t2},
                           follow=False)
    check("the web door accepts the new token", st in (302, 303),
          f"{st}")
    st, html, _ = mover2.get("/ledger")
    check("the ledger still carries the character's record (standings"
          " and the finished game)",
          st == 200 and mover_name in html and "1-0" in html, f"{st}")
    st, body = api_get(f"/api/game/{g2}", token=t2)
    check("the active game is untouched by the transfer",
          st == 200 and body.get("status") == "active"
          and body.get("moves") == ["e4"], f"{st} {body}")
    st, body = api("/api/move", {"token": tp1, "game_id": g2,
                                 "move": "e5"})
    check("the opponent plays on in the active game",
          st == 200 and body.get("played") == "e5", f"{st} {body}")
    st, body = api("/api/move", {"token": t2, "game_id": g2,
                                 "move": "Nf3"})
    check("the transferred character plays on under its new token",
          st == 200 and body.get("played") == "Nf3", f"{st} {body}")

    # --- the way back (§10.4), with the suspended guard -------------------------
    st, html, _ = holder_b.get(f"/characters/{mover_id}")
    holder_b.post(f"/characters/{mover_id}/transfer",
                  {"to_email": a_email, "csrf": csrf_of(html)},
                  follow=False)
    st, html, _ = holder_a.get("/dashboard")
    tid4 = tid_of(html, "accept")
    st, html, _ = holder_b.get(f"/characters/{mover_id}")
    holder_b.post(f"/characters/{mover_id}/suspend",
                  {"csrf": csrf_of(html)}, follow=False)
    st, body, _ = holder_a.post(f"/transfers/{tid4}/accept",
                                {"csrf": own_csrf(holder_a)},
                                follow=False)
    check("acceptance refused while the character is suspended (409;"
          " the transfer stays open)", st == 409, f"{st}")
    st, html, _ = holder_b.get(f"/characters/{mover_id}")
    holder_b.post(f"/characters/{mover_id}/suspend",
                  {"csrf": csrf_of(html)}, follow=False)
    st, html, _ = holder_a.post(f"/transfers/{tid4}/accept",
                                {"csrf": own_csrf(holder_a)},
                                follow=False)
    t3 = token_of(html)
    check("transfer back completes on the same road, new token issued",
          st == 200 and t3 and t3 != t2, f"{st}")
    st, body = porch(t2)
    check("the transfer-back kills the previous token (401)",
          st == 401, f"{st}")
    st, body = porch(t3)
    check("the character answers its original holder's new token",
          st == 200 and body.get("line", "").startswith(mover_name),
          f"{st} {body}")

    # --- the admin path (§10.1) --------------------------------------------------
    c_id = holder_id_of(admin, c_email)
    st, html, _ = admin.get("/admin")
    st, _, _ = admin.post(
        "/admin/transfers",
        {"character_id": str(partner_id), "to_holder_id": str(b_id),
         "csrf": csrf_of(html)}, follow=False)
    check("admin starts a transfer (redirect)", st in (302, 303),
          f"{st}")
    st, html, _ = holder_c.get(f"/characters/{partner_id}")
    check("the character page shows it waiting for the holder's"
          " approval, started by the admin",
          "waiting for your approval" in html and ADMIN_EMAIL in html,
          "")
    st, html, _ = holder_c.get("/dashboard")
    tid5 = tid_of(html, "approve")
    check("the current holder's dashboard carries the approval",
          tid5 is not None, "")
    st, html, _ = holder_b.get("/dashboard")
    st, body, _ = holder_b.post(f"/transfers/{tid5}/accept",
                                {"csrf": csrf_of(html)}, follow=False)
    check("the receiver cannot accept before the holder approves"
          " (409)", st == 409, f"{st}")
    st, body = porch(tp1)
    check("nothing has moved while approval is outstanding",
          st == 200, f"{st}")
    st, _, _ = holder_c.post(f"/transfers/{tid5}/approve",
                             {"csrf": own_csrf(holder_c)}, follow=False)
    check("the current holder approves (redirect)", st in (302, 303),
          f"{st}")
    st, html, _ = holder_b.get("/dashboard")
    st, html, _ = holder_b.post(f"/transfers/{tid5}/accept",
                                {"csrf": csrf_of(html)}, follow=False)
    tp2 = token_of(html)
    check("acceptance after approval completes the admin-started"
          " transfer, new token issued",
          st == 200 and tp2 and tp2 != tp1, f"{st}")
    st, body = porch(tp1)
    check("the admin-path transfer kills the old token (401)",
          st == 401, f"{st}")
    st, body = porch(tp2)
    check("the character answers under its new holder",
          st == 200 and body.get("line", "").startswith(partner_name),
          f"{st} {body}")

    # --- the admin path, declined at the approval step ---------------------------
    st, html, _ = admin.get("/admin")
    admin.post("/admin/transfers",
               {"character_id": str(mover_id), "to_holder_id": str(c_id),
                "csrf": csrf_of(html)}, follow=False)
    st, html, _ = holder_a.get("/dashboard")
    tid6 = tid_of(html, "approve")
    st, _, _ = holder_a.post(f"/transfers/{tid6}/decline",
                             {"csrf": csrf_of(html)}, follow=False)
    check("the current holder declines an admin-started transfer",
          st in (302, 303), f"{st}")
    st, body = porch(t3)
    check("a declined admin transfer moves nothing (token lives)",
          st == 200, f"{st}")
    st, html, _ = holder_a.get(f"/characters/{mover_id}")
    rows = html.count("<tr>")
    check("the character's transfer log carries the whole history"
          " (declined, cancelled, completed, declined)",
          all(w in html for w in ("declined", "cancelled", "completed"))
          and rows >= 5, f"rows={rows}")

    print()
    if FAILS:
        print(f"ITEMS 5+4 REHEARSAL FAILED: {len(FAILS)} check(s): {FAILS}")
        sys.exit(1)
    print("ITEMS 5+4 REHEARSAL PASSED: holder transfer + setup page"
          " verified.")


if __name__ == "__main__":
    main()
