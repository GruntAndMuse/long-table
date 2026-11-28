#!/usr/bin/env python3
"""The Long Table — comms app Phase 0 rehearsal: holder API tokens
+ the holder porch light. Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py … rehearsal13.py against the same instance (the
suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal14.py http://127.0.0.1:8126

Covers the Phase 0 brief's first-use gate fixture set
(comms-app/phase0-brief-2026-11-26.md):

- issue -> the token works at POST /api/holder/porch; re-issue ->
  the old token is refused 401 and the new one answers; revoke ->
  401; issue/revoke without CSRF refused 400; the signed-out
  issue redirects to login; the dashboard shows the active state
  (issued-at) and never the token value again.
- the token stores hashed: with LT_REHEARSAL_DB set (the local
  SQLite run), the holder_tokens row holds exactly sha256(token)
  and the raw token appears in no column; every accepted porch
  call writes a holder_presentations row.
- cross-holder isolation: two holders with interleaved unread
  replies — each porch reports only its own total, names only its
  own characters, and no parameter (a forged character_id /
  holder_id in the payload) widens the answer.
- cross-kind isolation: a character token at the holder porch is
  refused 401; a holder token at the character porch is refused
  401 — the two credential kinds are disjoint.
- a frozen holder's token is refused 401 (the freeze is per-call);
  unfreezing restores it.
- empty / single / many: zero unread -> "nothing waiting" and
  per_character []; exactly one -> singular wording ("1 new
  message", "1 from <name>"); several across two characters ->
  segments in character-id order and the per-character breakdown
  sums to the total; the porch total agrees with the dashboard's
  own unread badge rule on the same data.
- notifications ride separately: a character reply raises
  notifications_new by its dashboard notice without inflating
  holder_messages_new; the porch call clears neither count; the
  counts drop only through the existing reads (opening the web
  thread page; the dashboard's mark-all-read).
- a transferred-away character: unread replies in the old holder's
  thread count for NEITHER the old holder (no longer current) NOR
  the new holder (old-thread rows are not his thread).
- presentation shapes: the token as a JSON body field, as the
  X-Holder-Token header, and whitespace-padded (trimmed, as the
  character side trims); missing / bogus -> 401 with the lean
  door's {"error": "invalid token"}.
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/")
sys.argv = [sys.argv[0], sys.argv[1]]
import rehearsal1  # noqa: E402  (Client + flow helpers, house pattern)
from rehearsal1 import Client, csrf_of, csrf_for, PW  # noqa: E402
from rehearsal2 import setup2  # noqa: E402
from rehearsal3 import holder_id_of  # noqa: E402

ADMIN_EMAIL = os.environ["LT_ADMIN_EMAIL"]
ADMIN_PW = os.environ["LT_ADMIN_PASSWORD"]
DB_PATH = os.environ.get("LT_REHEARSAL_DB")

FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name
          + (f"  [{extra}]" if extra else ""))
    if not cond:
        FAILURES.append(name)


def api(path, payload=None, token=None, header="X-Holder-Token"):
    data = json.dumps(payload or {}).encode()
    headers = {"Content-Type": "application/json",
               "User-Agent": "Rehearsal14/1.0"}
    if token is not None:
        headers[header] = token
    req = urllib.request.Request(BASE + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except Exception:
            return e.code, {"raw": body}


def hporch(token, payload=None, header="X-Holder-Token"):
    """One holder-porch call. token=None sends no credential at all;
    otherwise the token rides the body field unless payload is given
    (then it rides the header)."""
    if payload is None:
        return api("/api/holder/porch", {"token": token})
    return api("/api/holder/porch", payload, token=token, header=header)


def cporch(token):
    return api("/api/porch", {"token": token})


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def token_of(html):
    m = re.search(r'<code class="token">([^<]+)</code>', html)
    return m.group(1) if m else None


def issue_holder_token(holder):
    st, html, _ = holder.get("/dashboard")
    st, html, _ = holder.post("/holder/api-token/issue",
                              {"csrf": csrf_of(html)}, follow=False)
    assert st == 200, f"holder token issue {st}"
    tok = token_of(html)
    assert tok, "no token rendered at issue"
    return tok


def char_reply(char_tok, body):
    st, r = api("/api/holder-messages",
                {"token": char_tok, "body": body})
    assert st == 200 and r.get("ok") is True, f"char reply {st} {r}"


def char_warm_read(char_tok):
    """A thread fetch (a read) before any reply: it registers this
    suite's (IP, UA) in the character's presentations, so a later
    reply is not a 'new context' — the same order rehearsal6 uses.
    Without it, a first reply from a new context adds a second
    dashboard notice (new_context) beside the reply's own."""
    headers = {"User-Agent": "Rehearsal14/1.0",
               "X-Character-Token": char_tok}
    req = urllib.request.Request(BASE + "/api/holder-messages",
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        assert r.status == 200


def badge_count(holder):
    """The dashboard nav's unread count, as base.html renders it —
    the porch total must agree with this on the same data (the
    count-source-divergence fixture)."""
    st, html, _ = holder.get("/dashboard")
    assert st == 200, f"dashboard {st}"
    m = re.search(r'class="nav-badge"[^>]*>(\d+) new<', html)
    return int(m.group(1)) if m else 0


def db_rows(sql, params=()):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def main():
    stamp = str(int(time.time()))[-6:]
    a_email = f"hp-a-{stamp}@example.com"
    b_email = f"hp-b-{stamp}@example.com"
    c_email = f"hp-c-{stamp}@example.com"
    name_a1 = f"PorchAone {stamp}"
    name_a2 = f"PorchAtwo {stamp}"
    name_b = f"PorchBee {stamp}"

    admin = admin_client()
    check("admin login", True)
    holder_a, cha1, a1_id, tok_a1 = setup2(admin, a_email, name_a1)
    # holder A holds TWO characters: create the second under A by hand
    st, html, _ = holder_a.get("/dashboard")
    st, _, hdrs = holder_a.post(
        "/characters", {"name": name_a2,
                        "about": f"{name_a2}, Phase 0 seat.",
                        "csrf": csrf_of(html)}, follow=False)
    a2_id = int(re.search(r"/characters/(\d+)",
                          hdrs.get("Location", "")).group(1))
    st, html, _ = holder_a.get(f"/characters/{a2_id}")
    csrf = csrf_of(html)
    holder_a.post(f"/characters/{a2_id}/approve", {"csrf": csrf},
                  follow=False)
    st, html, _ = holder_a.post(f"/characters/{a2_id}/issue-token",
                                {"csrf": csrf})
    tok_a2 = token_of(html)
    holder_b, chb, b_id, tok_b = setup2(admin, b_email, name_b)
    check("holders + characters set up (A holds two, B holds one)",
          bool(tok_a1 and tok_a2 and tok_b))
    char_warm_read(tok_a1)
    char_warm_read(tok_a2)
    char_warm_read(tok_b)

    # ------------------------------------------------ no token yet --
    st, body = hporch("bogus-token-value")
    check("porch with a bogus token is refused (401, lean error)",
          st == 401 and body.get("error") == "invalid token",
          f"{st} {body}")
    st, body = api("/api/holder/porch", {})
    check("porch with no token is refused (401)",
          st == 401 and body.get("error") == "invalid token", f"{st}")
    st, html, _ = holder_a.get("/dashboard")
    check("the dashboard offers Issue before any token exists",
          "App sign-in token" in html and "Issue token" in html
          and "No active token" in html)

    # ------------------------------------------------------- issue --
    htok_a = issue_holder_token(holder_a)
    check("issue renders the token exactly once, in the answer",
          len(htok_a) >= 32, f"len={len(htok_a)}")
    st, body = hporch(htok_a)
    check("the issued token answers the holder porch",
          st == 200 and body.get("holder") == a_email, f"{st} {body}")
    check("empty case: nothing waiting, per_character empty",
          body.get("holder_messages_new") == 0
          and body.get("per_character") == []
          and "nothing waiting" in body.get("line", "")
          and body.get("notifications_new") == 0,
          f"{body.get('line')}")
    check("the payload carries a live UTC as_of",
          str(body.get("as_of", "")).endswith("+00:00"), f"{body}")
    st, html, _ = holder_a.get("/dashboard")
    check("the dashboard now shows the active state + issued-at,"
          " and never the token value again",
          "An active token exists" in html and "issued" in html
          and htok_a not in html)
    anon = Client()
    st, _, hdrs = anon.post("/holder/api-token/issue", {},
                            follow=False)
    check("the signed-out issue redirects to login",
          st in (302, 303) and "/login" in hdrs.get("Location", ""),
          f"{st}")
    st, _, _ = holder_a.post("/holder/api-token/issue", {},
                             follow=False)
    check("issue without CSRF is refused (400)", st == 400, f"{st}")
    st, _, _ = holder_a.post("/holder/api-token/revoke", {},
                             follow=False)
    check("revoke without CSRF is refused (400)", st == 400, f"{st}")

    # --------------------------------------- presentation shapes ----
    st, body = api("/api/holder/porch", {}, token=htok_a)
    check("the token answers via the X-Holder-Token header",
          st == 200 and body.get("holder") == a_email, f"{st}")
    st, body = hporch("  " + htok_a + "  ")
    check("a whitespace-padded token is trimmed and answers",
          st == 200, f"{st}")
    st, body = api("/api/holder/porch", {}, token=htok_a,
                   header="X-Character-Token")
    check("the holder token under the CHARACTER header is refused"
          " (401) — the header names the kind", st == 401, f"{st}")

    # --------------------------------------- cross-kind isolation ---
    st, body = hporch(tok_a1)
    check("a character token at the holder porch is refused (401)",
          st == 401 and body.get("error") == "invalid token", f"{st}")
    st, body = cporch(htok_a)
    check("a holder token at the character porch is refused (401)",
          st == 401, f"{st} {body}")

    # -------------------------------------------- hashed at rest ----
    if DB_PATH and os.path.exists(DB_PATH):
        rows = db_rows("SELECT * FROM holder_tokens"
                       " WHERE revoked_at IS NULL")
        mine = [r for r in rows
                if r["token_hash"] == hashlib.sha256(
                    htok_a.encode()).hexdigest()]
        check("the stored row holds exactly sha256(token)",
              len(mine) == 1, f"{rows}")
        check("the raw token appears in no column of any row",
              all(htok_a not in str(v) for r in rows for v in r.values()))
        before = db_rows("SELECT COUNT(*) AS n FROM"
                         " holder_presentations")[0]["n"]
        st, _ = hporch(htok_a)
        after = db_rows("SELECT * FROM holder_presentations"
                        " ORDER BY id DESC LIMIT 1")
        check("an accepted porch call logs a holder_presentations row",
              st == 200 and len(after) == 1
              and after[0]["accepted"] == 1
              and after[0]["token_id"] == mine[0]["id"]
              and db_rows("SELECT COUNT(*) AS n FROM"
                          " holder_presentations")[0]["n"] == before + 1,
              f"{after}")
    else:
        check("hash/presentations DB checks skipped — no"
              " LT_REHEARSAL_DB file DB", True)

    # ------------------------------- single unread: singular words --
    char_reply(tok_a1, "First reply, for the porch.")
    st, body = hporch(htok_a)
    check("one unread reply: the total is 1",
          body.get("holder_messages_new") == 1, f"{body}")
    check("... the line singularizes exactly",
          "1 new message — 1 from " + name_a1 in body.get("line", ""),
          f"{body.get('line')}")
    check("... per_character names the one character, unread 1",
          body.get("per_character") == [
              {"character_id": a1_id, "character": name_a1,
               "unread": 1}], f"{body.get('per_character')}")
    check("the reply's dashboard notice raises notifications_new"
          " separately (1) without touching the message count",
          body.get("notifications_new") == 1
          and body.get("holder_messages_new") == 1, f"{body}")
    check("... and the line carries the notice clause, singular",
          "and 1 new notice" in body.get("line", ""),
          f"{body.get('line')}")
    st, body2 = hporch(htok_a)
    check("the porch clears nothing: a second call is identical"
          " in counts",
          body2.get("holder_messages_new") == 1
          and body2.get("notifications_new") == 1, f"{body2}")
    check("the porch total agrees with the dashboard badge rule"
          " on the same data", badge_count(holder_a) == 1,
          f"badge={badge_count(holder_a)}")

    # --------------------------- many unread, interleaved holders ---
    char_reply(tok_a1, "Second reply from the first character.")
    char_reply(tok_a2, "A reply from the second character.")
    char_reply(tok_a2, "And another from the second character.")
    htok_b = issue_holder_token(holder_b)
    char_reply(tok_b, "Bee's own reply, hers alone.")
    st, body_a = hporch(htok_a)
    st, body_b = hporch(htok_b)
    check("many: A's total is 4 (2 + 2 across his two characters)",
          body_a.get("holder_messages_new") == 4, f"{body_a}")
    check("many: the breakdown is in character-id order and sums"
          " to the total",
          [p["character_id"] for p in body_a["per_character"]]
          == sorted([a1_id, a2_id])
          and [p["unread"] for p in body_a["per_character"]] == [2, 2]
          and sum(p["unread"] for p in body_a["per_character"])
          == body_a["holder_messages_new"], f"{body_a}")
    check("many: the line pluralizes and names both, in id order",
          "4 new messages — 2 from " + name_a1 + ", 2 from "
          + name_a2 in body_a.get("line", ""), f"{body_a.get('line')}")
    check("cross-holder isolation: B sees only her own reply",
          body_b.get("holder_messages_new") == 1
          and body_b.get("per_character") == [
              {"character_id": b_id, "character": name_b, "unread": 1}]
          and name_a1 not in body_b.get("line", "")
          and name_a2 not in body_b.get("line", ""), f"{body_b}")
    st, body = api("/api/holder/porch",
                   {"character_id": a1_id, "holder_id": 999},
                   token=htok_b)
    check("no parameter widens the door: forged ids in the payload"
          " change nothing", st == 200
          and body.get("holder_messages_new") == 1
          and body.get("holder") == b_email, f"{st} {body}")

    # ------------------------------------ counts drop via the web ---
    st, html, _ = holder_a.get(f"/messages/{a1_id}")
    check("the web thread page renders (the holder's read)",
          st == 200, f"{st}")
    st, body = hporch(htok_a)
    check("after the thread read, only the other character's"
          " replies remain", body.get("holder_messages_new") == 2
          and body.get("per_character") == [
              {"character_id": a2_id, "character": name_a2,
               "unread": 2}], f"{body}")
    st, html, _ = holder_a.get("/dashboard")
    st, _, _ = holder_a.post("/notifications/read",
                             {"csrf": csrf_of(html)}, follow=False)
    check("mark-all-read on the dashboard answers (redirect)",
          st in (302, 303), f"{st}")
    st, body = hporch(htok_a)
    check("... and notifications_new drops to 0 while the message"
          " count stands", body.get("notifications_new") == 0
          and body.get("holder_messages_new") == 2, f"{body}")

    # --------------------------------------- re-issue and revoke ----
    htok_a2nd = issue_holder_token(holder_a)
    check("re-issue mints a different token", htok_a2nd != htok_a)
    st, body = hporch(htok_a)
    check("the old token dies at re-issue (401)", st == 401, f"{st}")
    st, body = hporch(htok_a2nd)
    check("the new token answers, counts unchanged",
          st == 200 and body.get("holder_messages_new") == 2, f"{st}")
    st, html, _ = holder_a.get("/dashboard")
    st, _, _ = holder_a.post("/holder/api-token/revoke",
                             {"csrf": csrf_of(html)}, follow=False)
    check("revoke answers (redirect to the dashboard)",
          st in (302, 303), f"{st}")
    st, body = hporch(htok_a2nd)
    check("the revoked token is refused (401)", st == 401, f"{st}")
    st, html, _ = holder_a.get("/dashboard")
    check("after revoke the dashboard offers Issue again",
          "No active token" in html and "Issue token" in html)
    check("revoke did NOT kill the holder's web session"
          " (the dashboard still answers)", st == 200, f"{st}")
    htok_a = issue_holder_token(holder_a)

    # ------------------------------------------------------ freeze --
    b_hid = holder_id_of(admin, b_email)
    st, html, _ = admin.get("/admin")
    admin.post(f"/admin/holders/{b_hid}/freeze",
               {"csrf": csrf_of(html)}, follow=False)
    st, body = hporch(htok_b)
    check("a frozen holder's token is refused (401, per-call)",
          st == 401 and body.get("error") == "invalid token", f"{st}")
    st, html, _ = admin.get("/admin")
    admin.post(f"/admin/holders/{b_hid}/freeze",
               {"csrf": csrf_of(html)}, follow=False)
    st, body = hporch(htok_b)
    check("unfreezing restores the token (no re-issue needed)",
          st == 200 and body.get("holder_messages_new") == 1, f"{st}")

    # ------------------------------------- transferred-away thread --
    # C receives A's first character; her unread replies sit in the
    # A-thread (holder_id = A). After the move they must count for
    # neither A (no longer the current holder) nor C (not her thread).
    holder_c = None
    st, html, _ = admin.get("/admin")
    admin.post("/admin/holders", {"email": c_email, "password": PW,
                                  "csrf": csrf_of(html)}, follow=False)
    holder_c = Client()
    st, _, _ = holder_c.post("/login", {"email": c_email,
                                        "password": PW}, follow=False)
    assert st in (302, 303), f"holder C login {st}"
    htok_c = issue_holder_token(holder_c)
    char_reply(tok_a1, "One more before the move.")
    st, body = hporch(htok_a)
    check("pre-transfer: A counts the moved character's replies",
          body.get("holder_messages_new") == 3, f"{body}")
    st, html, _ = holder_a.get(f"/characters/{a1_id}")
    st, _, _ = holder_a.post(
        f"/characters/{a1_id}/transfer",
        {"to_email": c_email, "csrf": csrf_of(html)}, follow=False)
    check("the transfer starts (redirect)", st in (302, 303), f"{st}")
    st, html, _ = holder_c.get("/dashboard")
    m = re.search(r"/transfers/(\d+)/accept", html)
    assert m, "no accept form on C's dashboard"
    st, html, _ = holder_c.post(f"/transfers/{m.group(1)}/accept",
                                {"csrf": csrf_of(html)}, follow=False)
    check("the receiver accepts (the new character token is shown)",
          st == 200 and token_of(html), f"{st}")
    st, body_a = hporch(htok_a)
    st, body_c = hporch(htok_c)
    check("transferred-away: the old thread counts for the OLD"
          " holder no longer — only his remaining character's 2",
          body_a.get("holder_messages_new") == 2
          and all(p["character_id"] != a1_id
                  for p in body_a["per_character"]), f"{body_a}")
    check("transferred-away: the old-thread rows are not the NEW"
          " holder's either — her porch is empty of them",
          body_c.get("holder_messages_new") == 0
          and body_c.get("per_character") == [], f"{body_c}")
    st, body = hporch(htok_a)
    check("final: A's porch still answers after it all",
          st == 200 and body.get("holder") == a_email, f"{st}")

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
