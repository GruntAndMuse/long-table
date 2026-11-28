#!/usr/bin/env python3
"""The Long Table — exit-test item 7 rehearsal: the holder-messages
inbox. Test data only.

Runs AFTER rehearsal.py, rehearsal1.py, rehearsal-api.py,
rehearsal2.py, rehearsal3.py, rehearsal4.py, rehearsal5.py,
rehearsal6.py and rehearsal7.py against the same instance (the
suites share one fresh database, in order):

  LT_ADMIN_EMAIL=... LT_ADMIN_PASSWORD=... \
      venv/bin/python rehearsal8.py http://127.0.0.1:8123

Covers item 7 (owner request, 2026-11-24): a holder-facing inbox —
one row per character the holder holds, on /messages.

- the signed-out and a signed-in character are redirected to the
  holder login (the wall's discipline); the dashboard links it.
- every character the holder holds gets a row, including one with
  no messages yet (empty-state text), so the roster is whole.
- the preview is the thread's LATEST message, either direction —
  a character reply shows as itself; a later holder message shows
  instead, marked as the holder's own ("You:").
- the unread count is the character's unread replies for THIS
  holder: it appears when a reply lands, survives inbox views
  (the list is a light, not the read), and clears only when the
  character page is viewed — the page is the read, as in item 3.
  (Item 25, 2026-11-26, adds the thread page /messages/<cid> as
  a second read surface carrying the same marking; the character
  page's read is unchanged and is the one exercised here.)
- a long latest message is truncated in the preview (an ellipsis
  shows; the tail does not reach the list).
- rows link to the conversation's own page — the character page
  at item 7; since item 25, the thread page /messages/<cid>.
- threads never cross holders: another holder's characters,
  previews and counts never appear in this holder's inbox, in
  either direction.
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
                 "User-Agent": "Rehearsal8/1.0"})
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
    headers = {"User-Agent": "Rehearsal8/1.0"}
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


def holder_post(holder, cid, text):
    # The CSRF comes from the dashboard, never the character page:
    # viewing the character page is the holder's read (item 3), so
    # fetching it here would clear the very unread state under
    # test. The session CSRF is the same on every page.
    st, _, _ = holder.post(
        f"/characters/{cid}/messages",
        {"body": text, "csrf": csrf_for(holder, "/dashboard")},
        follow=False)
    assert st in (302, 303), f"holder post {st}"


def inbox(holder):
    st, html, _ = holder.get("/messages")
    assert st == 200, f"inbox {st}"
    return html


def main():
    stamp = str(int(time.time()))[-6:]
    name_a1 = f"InboxOne {stamp}"
    name_a2 = f"InboxTwo {stamp}"
    name_b1 = f"InboxBee {stamp}"
    admin = admin_client()
    check("admin login", True)
    holder_a, cha, a1_id, tok_a = setup2(
        admin, f"inbox-a-{stamp}@example.com", name_a1)
    holder_b, chb, b1_id, tok_b = setup2(
        admin, f"inbox-b-{stamp}@example.com", name_b1)
    # Holder A's second character: created and approved, never
    # written to — her row is the empty-thread case.
    st, html, _ = holder_a.get("/dashboard")
    st, _, hdrs = holder_a.post(
        "/characters", {"name": name_a2,
                        "about": "Second seat, no letters yet.",
                        "csrf": csrf_of(html)}, follow=False)
    a2_id = int(re.search(r"/characters/(\d+)",
                          hdrs.get("Location", "")).group(1))
    st, html, _ = holder_a.get(f"/characters/{a2_id}")
    holder_a.post(f"/characters/{a2_id}/approve",
                  {"csrf": csrf_of(html)}, follow=False)
    check("two holders, three characters set up", True)

    # --------------------------------------------------- gates ----
    anon = Client()
    st, _, hdrs = anon.req("GET", "/messages", follow=False)
    check("the signed-out inbox redirects to the holder login",
          st in (302, 303)
          and "/login" in hdrs.get("Location", ""), f"{st}")
    st, _, hdrs = cha.req("GET", "/messages", follow=False)
    check("a signed-in character is redirected too (holders only)",
          st in (302, 303)
          and "/login" in hdrs.get("Location", ""), f"{st}")
    st, html, _ = holder_a.get("/dashboard")
    check("the dashboard links the inbox", "/messages" in html)

    # ----------------------------------------------- the roster ---
    html = inbox(holder_a)
    check("the inbox lists every character the holder holds",
          name_a1 in html and name_a2 in html)
    check("characters with no messages yet still get a row"
          " (empty state)", html.count("No messages yet") >= 2,
          f"{html.count('No messages yet')}")
    check("no unread badge anywhere at baseline",
          " new]" not in html)
    check("rows link to the thread page (item 25)",
          f'href="/messages/{a1_id}"' in html
          and f'href="/messages/{a2_id}"' in html)

    # --------------------------- holder B's thread (isolation) ----
    holder_post(holder_b, b1_id, "B holder opens the thread.")
    st, body_r = api("/api/holder-messages",
                     {"token": tok_b,
                      "body": "B thread secret words, from B1."})
    assert st == 200, f"B reply {st} {body_r}"
    html_b = inbox(holder_b)
    check("holder B's inbox shows B's own thread: preview + count",
          name_b1 in html_b
          and "B thread secret words" in html_b
          and "[1 new]" in html_b)
    html = inbox(holder_a)
    check("holder A's inbox shows none of B's thread",
          name_b1 not in html
          and "B thread secret words" not in html
          and "B holder opens" not in html)

    # ------------------------------ A's thread: the round trip ----
    holder_post(holder_a, a1_id,
                "Inbox check one — hello from your holder.")
    st, body_r = api("/api/holder-messages",
                     {"token": tok_a,
                      "body": "Inbox reply one — received, answered."})
    check("the character replies through the API",
          st == 200 and body_r.get("ok") is True, f"{st} {body_r}")
    html = inbox(holder_a)
    check("the preview is the latest message (the reply)",
          "Inbox reply one" in html)
    check("the unread count names the one unread reply",
          "[1 new]" in html)
    html = inbox(holder_a)
    check("viewing the inbox does NOT clear the count"
          " (the list is a light, not the read)",
          "[1 new]" in html)
    st, thread = api_get("/api/holder-messages", tok_a)
    mine = [m for m in thread["messages"] if m["author"] == "character"]
    check("... and the reply is still unread at the thread door",
          len(mine) == 1 and mine[0]["read"] is False, f"{thread}")

    holder_post(holder_a, a1_id,
                "Inbox check two — the latest word is mine.")
    html = inbox(holder_a)
    check("a later holder message becomes the preview"
          " (either direction), marked as his own",
          "Inbox check two" in html and "You:" in html)
    check("the earlier reply is still unread beneath it",
          "[1 new]" in html)

    st, _, _ = holder_a.get(f"/characters/{a1_id}")
    html = inbox(holder_a)
    check("viewing the character page clears the count"
          " (the page is the read)",
          "[1 new]" not in html and " new]" not in html)
    check("the preview survives the read, unchanged",
          "Inbox check two" in html)
    check("the untouched character's row is still the empty state",
          name_a2 in html and "No messages yet" in html)

    # --------------------------------------------- truncation -----
    long_body = ("A very long reply that runs on and on. " * 6
                 + "TAILMARKER")
    st, body_r = api("/api/holder-messages",
                     {"token": tok_a, "body": long_body})
    assert st == 200, f"long reply {st} {body_r}"
    html = inbox(holder_a)
    check("a long latest message is truncated in the preview",
          "…" in html and "TAILMARKER" not in html)
    check("the truncated reply counts as unread, as any reply does",
          "[1 new]" in html)
    html_b = inbox(holder_b)
    check("holder B's inbox is untouched by A's long reply",
          "TAILMARKER" not in html_b
          and "A very long reply" not in html_b)

    print(f"\n{len(FAILURES)} FAILURES" if FAILURES else "\nALL PASS")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
