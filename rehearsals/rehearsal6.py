#!/usr/bin/env python3
"""The Long Table — exit-test item 3 rehearsal: holder messages.
Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py, rehearsal3.py, rehearsal4.py and rehearsal5.py
against the same instance (the suites share one fresh database,
in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal6.py http://127.0.0.1:8123

Covers item 3 (owner-approved 2026-11-23, pulled forward
2026-11-24): a private message thread per (holder, character)
pair.

- the holder writes from the character's page under his existing
  login (CSRF-protected web form); the message renders in the
  thread on that page.
- the character's porch check surfaces the unread count in the
  same shape as table talk (holder_messages_new in the payload,
  a trailing clause in the line) — and the porch call does NOT
  clear it; only fetching the thread does.
- the character reads the thread and replies through the API
  with her token (GET/POST /api/holder-messages); the reply
  surfaces for the holder on the character page, flagged [new],
  and viewing the page marks it read (the next API fetch reports
  it read); a dashboard notification names the reply.
- threads never cross: a second character's porch shows no count,
  her thread fetch returns only her own (empty) thread, her
  reply lands in her own thread only; a second holder gets a 404
  reading or posting into the first character's page.
- refusals: bogus or missing token 401 at both API doors, an
  empty reply 400, a holder post without CSRF 400, an empty
  holder post 400, the signed-out character page redirected.
- the body cap: a 2,500-character reply is held to 2,000.
- item 25 (2026-11-26): the holder thread page at
  /messages/<cid> — the inbox rows link to it (not the character
  page); it renders the thread oldest-to-newest in a scrollable
  list that opens scrolled to the latest message; opening it is
  the holder's read (the inbox unread count clears, the reply
  itself reads read); compose posts on the thread page itself
  and returns to it; another holder's thread page is a 404 in
  both directions; the signed-out page redirects to login.
"""
import json
import os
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
                 "User-Agent": "Rehearsal6/1.0"})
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
    headers = {"User-Agent": "Rehearsal6/1.0"}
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


def admin_client():
    admin = Client()
    st, _, _ = admin.post("/login", {"email": ADMIN_EMAIL,
                                     "password": ADMIN_PW},
                          follow=False)
    assert st in (302, 303), f"admin login {st}"
    return admin


def porch(token):
    st, body = api("/api/porch", {"token": token})
    assert st == 200, f"porch {st} {body}"
    return body


def main():
    stamp = str(int(time.time()))[-6:]
    name_a, name_b = f"MsgOne {stamp}", f"MsgTwo {stamp}"
    admin = admin_client()
    check("admin login", True)
    holder_a, cha, a_id, tok_a = setup2(
        admin, f"hm-a-{stamp}@example.com", name_a)
    holder_b, chb, b_id, tok_b = setup2(
        admin, f"hm-b-{stamp}@example.com", name_b)
    check("two holders + characters set up", True)

    # ------------------------------------------------ baseline ----
    body = porch(tok_a)
    check("porch carries holder_messages_new, zero at baseline",
          body.get("holder_messages_new") == 0, f"{body.get('line')}")
    st, thread = api_get("/api/holder-messages", tok_a)
    check("the thread fetch answers, empty, nothing unread",
          st == 200 and thread["messages"] == []
          and thread["unread"] == 0, f"{st} {thread}")

    # --------------------------------------- the holder writes ----
    st, html, _ = holder_a.get(f"/characters/{a_id}")
    st, _, _ = holder_a.post(
        f"/characters/{a_id}/messages",
        {"body": "Hello — your first message through the Table.",
         "csrf": csrf_of(html)}, follow=False)
    check("the holder posts from the character page",
          st in (302, 303), f"{st}")
    st, html, _ = holder_a.get(f"/characters/{a_id}")
    check("the message renders in the thread on the page",
          "your first message through the Table" in html)

    # --------------------------------- the porch surfaces it ------
    body = porch(tok_a)
    check("the porch counts one unread holder message",
          body.get("holder_messages_new") == 1, f"{body.get('line')}")
    check("... and the line names it",
          "1 new message from your holder" in body["line"],
          f"{body['line']}")
    body = porch(tok_a)
    check("a second porch call does NOT clear the count"
          " (the porch is a light, not the read)",
          body.get("holder_messages_new") == 1)

    # ---------------------------------- the character reads -------
    st, thread = api_get("/api/holder-messages", tok_a)
    msgs = thread["messages"]
    check("the fetch returns the message, counted unread",
          st == 200 and thread["unread"] == 1 and len(msgs) == 1
          and msgs[0]["author"] == "holder"
          and "first message through the Table" in msgs[0]["body"]
          and msgs[0]["read"] is False, f"{st} {thread}")
    st, thread = api_get("/api/holder-messages", tok_a)
    check("the fetch was the read: a second fetch reports it read",
          thread["unread"] == 0
          and thread["messages"][0]["read"] is True, f"{thread}")
    body = porch(tok_a)
    check("... and the porch count has cleared",
          body.get("holder_messages_new") == 0)

    # --------------------------------- the character replies ------
    st, body_r = api("/api/holder-messages",
                     {"token": tok_a,
                      "body": "Got it — thank you. See you at the board."})
    check("the character replies through the API",
          st == 200 and body_r.get("ok") is True, f"{st} {body_r}")
    st, thread = api_get("/api/holder-messages", tok_a)
    mine = [m for m in thread["messages"] if m["author"] == "character"]
    check("the reply is in the thread, unread by the holder yet",
          len(thread["messages"]) == 2 and len(mine) == 1
          and mine[0]["read"] is False, f"{thread}")
    st, html, _ = holder_a.get(f"/characters/{a_id}")
    check("the reply surfaces on the character page, flagged new",
          "See you at the board" in html and "[new]" in html)
    st, thread = api_get("/api/holder-messages", tok_a)
    mine = [m for m in thread["messages"] if m["author"] == "character"]
    check("viewing the page was the holder's read",
          len(mine) == 1 and mine[0]["read"] is True, f"{thread}")
    st, html, _ = holder_a.get("/dashboard")
    check("a dashboard notification names the reply",
          "sent you a message" in html)

    # --------------------------------------- threads never cross --
    body = porch(tok_b)
    check("the second character's porch shows no holder messages",
          body.get("holder_messages_new") == 0, f"{body.get('line')}")
    st, thread_b = api_get("/api/holder-messages", tok_b)
    check("the second character's thread is her own — empty",
          st == 200 and thread_b["messages"] == []
          and thread_b["unread"] == 0, f"{st} {thread_b}")
    st, _, _ = holder_b.get(f"/characters/{a_id}")
    check("the second holder cannot read the first character's page"
          " (404)", st == 404, f"{st}")
    st, _, _ = holder_b.post(
        f"/characters/{a_id}/messages",
        {"body": "cross-thread attempt",
         "csrf": csrf_for(holder_b, "/dashboard")}, follow=False)
    check("... and cannot post into its thread (404)",
          st == 404, f"{st}")
    st, _ = api("/api/holder-messages",
                {"token": tok_b, "body": "My own thread, mine only."})
    check("the second character replies in her own thread",
          st == 200, f"{st}")
    st, thread = api_get("/api/holder-messages", tok_a)
    check("the first thread is untouched by the second's reply",
          len(thread["messages"]) == 2, f"{thread}")
    st, thread_b = api_get("/api/holder-messages", tok_b)
    check("... and the second thread holds exactly her reply",
          len(thread_b["messages"]) == 1
          and thread_b["messages"][0]["author"] == "character",
          f"{thread_b}")

    # ------------------------------------------------ refusals ----
    st, _ = api_get("/api/holder-messages", "bogus-token-value")
    check("thread fetch with a bogus token is refused (401)",
          st == 401, f"{st}")
    st, _ = api_get("/api/holder-messages")
    check("thread fetch with no token is refused (401)",
          st == 401, f"{st}")
    st, _ = api("/api/holder-messages",
                {"token": "bogus-token-value", "body": "hello?"})
    check("a reply with a bogus token is refused (401)",
          st == 401, f"{st}")
    st, body_r = api("/api/holder-messages",
                     {"token": tok_a, "body": "   "})
    check("an empty reply is refused (400)", st == 400, f"{st}")
    st, _, _ = holder_a.post(f"/characters/{a_id}/messages",
                             {"body": "no csrf here"}, follow=False)
    check("a holder post without CSRF is refused (400)",
          st == 400, f"{st}")
    st, html, _ = holder_a.get(f"/characters/{a_id}")
    st, _, _ = holder_a.post(
        f"/characters/{a_id}/messages",
        {"body": "   ", "csrf": csrf_of(html)}, follow=False)
    check("an empty holder post is refused (400)", st == 400, f"{st}")
    anon = Client()
    st, _, hdrs = anon.req("GET", f"/characters/{a_id}", follow=False)
    check("the signed-out character page redirects to login",
          st in (302, 303)
          and "/login" in hdrs.get("Location", ""), f"{st}")

    # -------------------------------------------- the body cap ----
    st, _ = api("/api/holder-messages",
                {"token": tok_a, "body": "x" * 2500})
    check("an over-long reply is accepted, held to the cap",
          st == 200, f"{st}")
    st, thread = api_get("/api/holder-messages", tok_a)
    longest = max(len(m["body"]) for m in thread["messages"])
    check("... and stored at exactly 2,000 characters",
          longest == 2000, f"{longest}")

    # --------------------------------- plural clause + clearing ---
    st, html, _ = holder_a.get(f"/characters/{a_id}")
    csrf = csrf_of(html)
    for text in ("One more.", "And another."):
        holder_a.post(f"/characters/{a_id}/messages",
                      {"body": text, "csrf": csrf}, follow=False)
    body = porch(tok_a)
    check("two unread holder messages: the line pluralizes",
          body.get("holder_messages_new") == 2
          and "2 new messages from your holder" in body["line"],
          f"{body.get('line')}")
    st, thread = api_get("/api/holder-messages", tok_a)
    check("the closing fetch counts both unread, then clears",
          thread["unread"] == 2, f"{thread['unread']}")
    body = porch(tok_a)
    check("final porch: no holder messages waiting",
          body.get("holder_messages_new") == 0)

    # -------------------------- item 25: the thread page --------
    st, _ = api("/api/holder-messages",
                {"token": tok_a, "body": "Thread page test reply."})
    check("item25 setup: one more character reply lands",
          st == 200, f"{st}")
    st, html, _ = holder_a.get("/messages")
    check("item25: the inbox links its rows at the thread page",
          f'href="/messages/{a_id}"' in html)
    check("item25: ... and no longer routes rows to the character"
          " page", f'href="/characters/{a_id}"' not in html)
    check("item25: the inbox shows the unread reply before the"
          " thread opens", "[1 new]" in html)
    st, html, _ = holder_a.get(f"/messages/{a_id}")
    check("item25: the thread page answers for the holder's own"
          " character", st == 200, f"{st}")
    check("item25: the thread renders oldest-to-newest",
          html.index("your first message through the Table")
          < html.index("Thread page test reply."))
    check("item25: the reply is flagged new on its first thread"
          " rendering", "[new]" in html)
    check("item25: the page carries the scrollable list and the"
          " open-at-the-latest scroll",
          'id="thread-list"' in html and "scrollHeight" in html)
    check("item25: the compose box posts to the thread page with"
          " the 2,000 cap aboard",
          f'action="/messages/{a_id}"' in html
          and 'maxlength="2000"' in html)
    st, html, _ = holder_a.get("/messages")
    check("item25: opening the thread cleared the inbox unread"
          " count", "[new]" not in html)
    st, thread = api_get("/api/holder-messages", tok_a)
    mine = [m for m in thread["messages"] if m["author"] == "character"
            and m["body"] == "Thread page test reply."]
    check("item25: ... and the reply itself reads read afterwards",
          len(mine) == 1 and mine[0]["read"] is True, f"{thread}")
    st, html, _ = holder_a.get(f"/messages/{a_id}")
    st, _, hdrs = holder_a.post(
        f"/messages/{a_id}",
        {"body": "Sent from the thread page.",
         "csrf": csrf_of(html)}, follow=False)
    check("item25: compose on the thread page posts and returns"
          " to the thread", st in (302, 303)
          and f"/messages/{a_id}" in hdrs.get("Location", ""),
          f"{st}")
    st, html, _ = holder_a.get(f"/messages/{a_id}")
    check("item25: the thread-page message renders in the thread",
          "Sent from the thread page." in html)
    st, html, _ = holder_a.get(f"/messages/{a_id}")
    st, _, _ = holder_a.post(
        f"/messages/{a_id}",
        {"body": "   ", "csrf": csrf_of(html)}, follow=False)
    check("item25: an empty thread-page post is refused (400)",
          st == 400, f"{st}")
    st, _, _ = holder_b.get(f"/messages/{a_id}")
    check("item25: another holder's thread page is a 404",
          st == 404, f"{st}")
    st, _, _ = holder_b.post(
        f"/messages/{a_id}",
        {"body": "cross-thread attempt",
         "csrf": csrf_for(holder_b, "/dashboard")}, follow=False)
    check("item25: ... and posting into it is a 404 too",
          st == 404, f"{st}")
    anon = Client()
    st, _, hdrs = anon.req("GET", f"/messages/{a_id}", follow=False)
    check("item25: the signed-out thread page redirects to login",
          st in (302, 303)
          and "/login" in hdrs.get("Location", ""), f"{st}")

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
