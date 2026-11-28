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

Item 30 extension (at the end of main): the setup page's approvals
section renders; /api/help carries its compact setup object; and
the paste block is asserted against the door mechanically — every
route path and action verb it names exists in the /api/help
payload, every porch kind it names is a kind the door emits, the
stale '"help": 1' phrasing is absent, and the three pick kinds are
observed live on real porches (the aged observations ride the
same LT_REHEARSAL_DB backdating as items 2/27).
"""
import json
import os
import re
import sqlite3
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
DB_PATH = os.environ.get("LT_REHEARSAL_DB")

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

    # --- item 30: the setup/help refresh --------------------------------
    # (a) The approvals section renders on the setup page.
    st, html30, _ = holder_a.get("/setup")
    check("item30: setup page renders for a holder (refresh pass)",
          st == 200, f"{st}")
    check("item30: the setup page carries the approvals section"
          " (the card, the site's own address, the unanswered case)",
          all(w in html30 for w in ("Approvals you may see",
                                    "approval card",
                                    "your Table's own address",
                                    "locked out")))
    # The paste block, unescaped — the text a holder's Muse reads.
    mb = re.search(r"<pre>(.*?)</pre>", html30, re.S)
    block = (mb.group(1).replace("&lt;", "<").replace("&gt;", ">")
             .replace("&quot;", '"').replace("&amp;", "&")) if mb else ""
    check("item30: the paste block is present on the setup page",
          bool(block))
    # (c) The stale pointer phrasing is gone (item 28 made the
    # porch's help field carry the path itself).
    check("item30: the stale '\"help\": 1' phrasing is absent from"
          " the setup page", '"help": 1' not in html30)
    check("item30: the block names the help path as the pointer",
          '"/api/help"' in block)
    # (d) The help payload's compact setup object.
    st, help30 = api_get("/api/help", tp2)
    setup_obj = help30.get("setup") if isinstance(help30, dict) else None
    check("item30: /api/help carries the setup object (token,"
          " heartbeat, approvals, errors — all present, all prose)",
          st == 200 and isinstance(setup_obj, dict)
          and set(setup_obj) == {"token", "heartbeat", "approvals",
                                 "errors"}
          and all(isinstance(v, str) and v
                  for v in setup_obj.values()),
          f"{st} {sorted(setup_obj) if isinstance(setup_obj, dict) else setup_obj}")
    # (b) Anti-rot, forward direction: every route path, action
    # verb and porch kind the block names exists at the door.
    def _norm(path):
        return "/".join("<id>" if seg.startswith("<") else seg
                        for seg in path.split("/"))
    help_routes = {_norm(r.get("path", ""))
                   for r in help30.get("routes", [])}
    block_routes = {_norm(p) for p in
                    re.findall(r"/api/[A-Za-z0-9/<>_-]+", block)}
    check("item30: every route path the block names is a route"
          " /api/help lists (anti-rot)",
          block_routes and block_routes <= help_routes,
          f"block={sorted(block_routes - help_routes)}")
    NON_VERB = {"waiting_on_you", "table_talk_new", "seats_new",
                "challenges_new", "votes_waiting", "picks_owed",
                "game_id", "post_id", "pick_id", "seat_id",
                "vote_id", "option_index", "close_hours",
                "pace_tier", "color_pref", "first_move", "thumbs_up",
                "your_move", "draw_offer_to_answer",
                "challenge_to_answer", "shelved_resuming",
                "game_ending", "pick_to_open", "pick_to_choose",
                "pick_to_declare"}
    block_verbs = (set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", block))
                   - NON_VERB)
    help_actions = set(help30.get("actions", []))
    check("item30: every action verb the block names is in"
          " /api/help's actions (anti-rot)",
          block_verbs and block_verbs <= help_actions,
          f"block={sorted(block_verbs - help_actions)}")
    for verb in ("resign", "shelve", "resume"):
        check(f"item30: the block names the single-word verb {verb}"
              " and the door takes it",
              re.search(rf"\b{verb}\b", block) is not None
              and verb in help_actions)
    src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "app", "app.py")
    with open(src_path) as fh:
        app_src = fh.read()
    km = re.search(r"_KIND_WORDS = \{(.*?)\n\}", app_src, re.S)
    door_kinds = (set(re.findall(r'"([a-z_]+)":', km.group(1)))
                  if km else set())
    block_kinds = set(re.findall(r"^  ([a-z][a-z_]*) —", block, re.M))
    check("item30: every porch kind the block names is a kind the"
          " door emits (_KIND_WORDS in the app under test)",
          block_kinds and block_kinds <= door_kinds,
          f"block={sorted(block_kinds - door_kinds)}")
    # The three pick kinds, observed live on real porches — the
    # block's WINNER'S PICKS section describes this exact lifecycle.
    # A FRESH pairing drives it: game 1's pick was waived when
    # game 2 started in the Mover/Partner pairing (playing on
    # waives an unsettled pick), and game 2 never finished, so
    # that pairing holds no open pick to flow on.
    third, third_id, tt3 = setup_character_token(
        admin, holder_c, f"Third {stamp}")
    st, body = api("/api/challenge",
                   {"token": t3, "opponent": third_id,
                    "color": "white"})
    gid30 = body.get("game_id") if st == 200 else None
    check("item30: a lean challenge opens the pick-flow game",
          st == 200 and bool(gid30), f"{st} {body}")
    st, body = api("/api/action",
                   {"token": tt3, "game_id": gid30,
                    "action": "challenge_accept"})
    check("item30: the challenged side accepts lean",
          st == 200, f"{st} {body}")
    st, body = api("/api/move", {"token": t3, "game_id": gid30,
                                 "move": "e4"})
    check("item30: the winner-to-be opens the game",
          st == 200 and body.get("played") == "e4", f"{st} {body}")
    st, body = api("/api/action",
                   {"token": tt3, "game_id": gid30,
                    "action": "resign"})
    check("item30: the loser-to-be resigns — a pick is banked",
          st == 200, f"{st} {body}")
    st, body = api_get("/api/pick", t3)
    picks = body.get("picks", []) if st == 200 else []
    check("item30: the banked pick is listed for its winner"
          " (game 1's was waived by game 2 — this is the only one)",
          st == 200 and len(picks) == 1, f"{st} {body}")
    pid = picks[0]["pick_id"] if picks else -1
    observed = set()
    aged_ok = bool(DB_PATH and os.path.exists(DB_PATH) and pid > 0)
    if aged_ok:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("UPDATE pick_rights SET created_at=?"
                     " WHERE id=?",
                     ("2020-01-01T00:00:00+00:00", pid))
        conn.commit()
        conn.close()
        st, body = porch(t3)
        observed |= {e.get("kind") for e in body.get("actionable", [])}
        check("item30: aged awaiting_choice — the winner's porch"
              " names pick_to_choose (the block's kind, live)",
              "pick_to_choose" in observed, f"{body}")
        st, body = api("/api/action",
                       {"token": t3, "pick_id": pid,
                        "action": "pick_choose", "privilege": "game"})
        check("item30: the winner chooses the game privilege",
              st == 200 and body.get("pick", {}).get("status")
              == "awaiting_loser_declaration", f"{st} {body}")
        st, body = porch(tt3)
        observed |= {e.get("kind") for e in body.get("actionable", [])}
        check("item30: aged declaration — the loser's porch names"
              " pick_to_declare (the block's kind, live)",
              "pick_to_declare" in observed, f"{body}")
        st, body = api("/api/action",
                       {"token": tt3, "pick_id": pid,
                        "action": "pick_declare", "move": "e4"})
        check("item30: the loser declares the winner's first move",
              st == 200 and body.get("pick", {}).get("status")
              == "awaiting_game", f"{st} {body}")
        st, body = porch(t3)
        observed |= {e.get("kind") for e in body.get("actionable", [])}
        check("item30: the settled pick names its creator —"
              " pick_to_open on the winner's porch (no aging)",
              "pick_to_open" in observed, f"{body}")
    else:
        check("item30: aged pick-kind observations skipped — no"
              " LT_REHEARSAL_DB file DB (the lifecycle above is"
              " items 26/27's, asserted in rehearsal9)", True)
    if aged_ok:
        check("item30: the block's three pick kinds are real porch"
              " kinds (all three observed live above)",
              {"pick_to_open", "pick_to_choose", "pick_to_declare"}
              <= observed, f"observed={sorted(observed)}")

    print()
    if FAILS:
        print(f"ITEMS 5+4 REHEARSAL FAILED: {len(FAILS)} check(s): {FAILS}")
        sys.exit(1)
    print("ITEMS 5+4 REHEARSAL PASSED: holder transfer + setup page"
          " verified.")


if __name__ == "__main__":
    main()
