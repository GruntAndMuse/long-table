"""The Long Table — Phase 0: the door.

Holder accounts + login (argon2id, rate limits, optional TOTP second factor),
character creation with holder name-approval, character sign-in tokens
(hashed server-side, shown once, every presentation logged, new-context
presentation notifies the holder), token revoke/re-issue, admin freeze.

Design: DESIGN.md §3a/§3e. Threat model: THREAT-MODEL.md.
No public registration: holder accounts are created by the admin only —
invite-only by construction (§2.3).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from flask import (Flask, Response, abort, g, redirect, render_template,
                   request, url_for)

import chess
import chess.pgn

import db

app = Flask(__name__)
ph = PasswordHasher()  # argon2id


# ---------------------------------------------------------- request log --
# Issue-1 diagnosis (owner carve-out 2026-11-23): one REQLOG line per
# request to stderr (the container log), written when the server has
# pulled the response body from the app — `complete=1` is the marker
# that the app handed off every byte; a dropped response WITH a
# complete=1 line died downstream of the app, one without died at or
# inside it. Logging only: status, headers and body pass through
# untouched; the one addition is an X-Request-Id response header so a
# client can name its own request in the log.
import itertools
import sys

_req_counter = itertools.count(1)


class _ReqLogBody:
    def __init__(self, body, done):
        self._body = body
        self._done = done
        self.bytes = 0
        self.complete = False

    def __iter__(self):
        try:
            for chunk in self._body:
                self.bytes += len(chunk)
                yield chunk
            self.complete = True
        finally:
            self._done(self.bytes, self.complete)

    def close(self):
        if hasattr(self._body, "close"):
            self._body.close()


class _ReqLogMiddleware:
    def __init__(self, wsgi):
        self.wsgi = wsgi

    def __call__(self, environ, start_response):
        rid = "%d-%d" % (os.getpid(), next(_req_counter))
        t0 = time.monotonic()
        captured = {}

        def sr(status, headers, exc_info=None):
            captured["status"] = status
            return start_response(
                status, list(headers) + [("X-Request-Id", rid)], exc_info)

        def done(nbytes, complete):
            ms = int((time.monotonic() - t0) * 1000)
            print("REQLOG id=%s %s %s status=%s bytes=%d ms=%d complete=%d"
                  % (rid, environ.get("REQUEST_METHOD", "?"),
                     environ.get("PATH_INFO", "?"),
                     (captured.get("status") or "?").split(" ")[0],
                     nbytes, ms, 1 if complete else 0),
                  file=sys.stderr, flush=True)

        return _ReqLogBody(self.wsgi(environ, sr), done)


app.wsgi_app = _ReqLogMiddleware(app.wsgi_app)

HOLDER_SESSION_DAYS = 7
CHARACTER_SESSION_DAYS = 30
PREAUTH_MINUTES = 5
LOGIN_FAIL_WINDOW_MIN = 15
LOGIN_FAIL_MAX_PER_EMAIL = 5
LOGIN_FAIL_MAX_PER_IP = 20
FAILED_NOTIFY_THRESHOLD = 5

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _\-']{1,31}$")


def now():
    return datetime.now(timezone.utc)


def now_s():
    return now().isoformat()


def sha256(s):
    return hashlib.sha256(s.encode()).hexdigest()


def client_ip():
    # Behind the Cloudflare Tunnel the original client arrives in
    # CF-Connecting-IP; locally / on the LAN it is the peer address.
    return (request.headers.get("CF-Connecting-IP")
            or request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            or request.remote_addr or "unknown")


def client_ua():
    return (request.headers.get("User-Agent") or "unknown")[:300]


# ------------------------------------------------------------- sessions ----

def create_session(kind, holder_id=None, character_id=None, days=None,
                   minutes=None):
    raw = secrets.token_urlsafe(32)
    exp = now() + (timedelta(minutes=minutes) if minutes
                   else timedelta(days=days or HOLDER_SESSION_DAYS))
    db.connect().insert_id(
        "INSERT INTO sessions (session_hash, kind, holder_id, character_id,"
        " csrf, created_at, expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (sha256(raw), kind, holder_id, character_id,
         secrets.token_urlsafe(24), now_s(), exp.isoformat()))
    return raw


def load_session():
    raw = request.cookies.get("lt_session")
    if not raw:
        return None
    s = db.connect().one(
        "SELECT * FROM sessions WHERE session_hash=%s", (sha256(raw),))
    if not s or s["expires_at"] <= now_s():
        return None
    return s


def set_session_cookie(resp, raw, days=HOLDER_SESSION_DAYS):
    resp.set_cookie("lt_session", raw, max_age=days * 86400, httponly=True,
                    samesite="Lax",
                    secure=os.environ.get("LT_COOKIE_SECURE") == "1")
    return resp


def destroy_session():
    raw = request.cookies.get("lt_session")
    if raw:
        db.connect().execute(
            "DELETE FROM sessions WHERE session_hash=%s", (sha256(raw),))


def kill_holder_sessions(holder_id):
    c = db.connect()
    c.execute("DELETE FROM sessions WHERE holder_id=%s AND kind IN"
              " ('holder','preauth')", (holder_id,))
    c.execute(
        "DELETE FROM sessions WHERE kind='character' AND character_id IN"
        " (SELECT id FROM characters WHERE holder_id=%s)", (holder_id,))


@app.before_request
def _load():
    g.session = load_session()
    g.holder = None
    g.character = None
    if g.session:
        c = db.connect()
        if g.session["kind"] == "holder" and g.session["holder_id"]:
            g.holder = c.one("SELECT * FROM holders WHERE id=%s",
                             (g.session["holder_id"],))
        elif g.session["kind"] == "character" and g.session["character_id"]:
            g.character = c.one("SELECT * FROM characters WHERE id=%s",
                                (g.session["character_id"],))


def require_holder():
    if not g.holder:
        abort(redirect(url_for("login")))
    if g.holder["is_frozen"]:
        abort(403)
    return g.holder


def require_admin():
    h = require_holder()
    if not h["is_admin"]:
        abort(403)
    return h


def check_csrf():
    if request.method == "POST":
        if not g.session or request.form.get("csrf") != g.session["csrf"]:
            abort(400)


@app.context_processor
def _ctx():
    # Item 16 (fix run 2026-11-26): the holder's aggregate unread
    # character-reply count, for the nav badge in base.html. One
    # small query, holder pages only (g.holder is None on character
    # and signed-out renders, and the API never renders templates).
    # The count is the inbox's own rule: author='character',
    # read_at IS NULL, in threads with characters this holder
    # CURRENTLY holds — it clears by the existing mechanics (the
    # character page is the read); no new read-state exists.
    unread = 0
    if g.holder:
        unread = db.connect().one(
            "SELECT COUNT(*) AS n FROM holder_messages hm"
            " JOIN characters ch ON ch.id = hm.character_id"
            " WHERE ch.holder_id=%s AND hm.holder_id=%s"
            " AND hm.author='character' AND hm.read_at IS NULL",
            (g.holder["id"], g.holder["id"]))["n"]
    return {"csrf": g.session["csrf"] if g.session else "",
            "holder": g.holder, "character": g.character,
            "holder_unread": unread,
            "champion_id": reigning_champion_id()}


def reigning_champion_id():
    """The Table Champion right now (DESIGN.md D7 + D8): the winner
    of the most recently settled title match, read off the seasons'
    champion record — the same derivation _seed_title_match uses
    for the previous champion. None while the title is vacant (no
    title match has been won yet). The #1 plate (D8) is a rendering
    of this record and nothing else: it appears when a title match
    settles, moves only when the next one settles, and is absent
    while the seat is empty. No new title state is stored for it."""
    r = db.connect().one(
        "SELECT champion_id FROM seasons WHERE champion_id IS NOT NULL"
        " ORDER BY number DESC")
    return r["champion_id"] if r else None


def notify(holder_id, kind, body):
    db.connect().insert_id(
        "INSERT INTO notifications (holder_id, kind, body, at)"
        " VALUES (%s,%s,%s,%s)", (holder_id, kind, body, now_s()))


def admin_action(admin, action, target):
    db.connect().insert_id(
        "INSERT INTO admin_log (admin_holder_id, action, target, at)"
        " VALUES (%s,%s,%s,%s)", (admin["id"], action, target, now_s()))


# ---------------------------------------------------------------- TOTP -----

def totp_code(secret_b32, for_time=None, digits=6, period=30):
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    counter = int((for_time or time.time()) // period)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF)
    return str(code % (10 ** digits)).zfill(digits)


def totp_verify(secret_b32, code):
    code = (code or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        return False
    return any(hmac.compare_digest(totp_code(secret_b32, time.time() + d), code)
               for d in (-30, 0, 30))


# --------------------------------------------------------------- routes ----

@app.route("/")
def index():
    if g.holder:
        return redirect(url_for("dashboard"))
    if g.character:
        return redirect(url_for("character_home"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html", error=None)
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    c = db.connect()
    ip = client_ip()
    since = (now() - timedelta(minutes=LOGIN_FAIL_WINDOW_MIN)).isoformat()
    f_email = c.one("SELECT COUNT(*) AS n FROM login_attempts WHERE email=%s"
                    " AND success=0 AND at>%s", (email, since))["n"]
    f_ip = c.one("SELECT COUNT(*) AS n FROM login_attempts WHERE ip=%s"
                 " AND success=0 AND at>%s", (ip, since))["n"]
    if f_email >= LOGIN_FAIL_MAX_PER_EMAIL or f_ip >= LOGIN_FAIL_MAX_PER_IP:
        return render_template(
            "login.html",
            error="Too many failed attempts. Try again in a few minutes."), 429
    holder = c.one("SELECT * FROM holders WHERE email=%s", (email,))
    ok = False
    if holder:
        try:
            ph.verify(holder["pw_hash"], password)
            ok = True
        except VerifyMismatchError:
            ok = False
    else:
        ph.hash(password)  # equalize timing; result discarded
    c.insert_id("INSERT INTO login_attempts (email, ip, success, at)"
                " VALUES (%s,%s,%s,%s)", (email, ip, 1 if ok else 0, now_s()))
    if not ok:
        if holder:
            hour_ago = (now() - timedelta(minutes=60)).isoformat()
            fails = c.one(
                "SELECT COUNT(*) AS n FROM login_attempts WHERE email=%s"
                " AND success=0 AND at>%s", (email, hour_ago))["n"]
            recent = c.one(
                "SELECT COUNT(*) AS n FROM notifications WHERE holder_id=%s"
                " AND kind='failed_signins' AND at>%s", (holder["id"], hour_ago))["n"]
            if fails >= FAILED_NOTIFY_THRESHOLD and recent == 0:
                notify(holder["id"], "failed_signins",
                       f"{fails} failed sign-in attempts against your account"
                       " in the last hour.")
        return render_template(
            "login.html", error="Email or password is not correct."), 401
    if holder["is_frozen"]:
        return render_template(
            "login.html",
            error="This account is frozen. Please contact the site owner."), 403
    if holder["totp_enabled"]:
        raw = create_session("preauth", holder_id=holder["id"],
                             minutes=PREAUTH_MINUTES)
        resp = redirect(url_for("login_totp"))
        return set_session_cookie(resp, raw, days=1)
    raw = create_session("holder", holder_id=holder["id"])
    resp = redirect(url_for("dashboard"))
    return set_session_cookie(resp, raw)


@app.route("/login/totp", methods=["GET", "POST"])
def login_totp():
    if not g.session or g.session["kind"] != "preauth":
        return redirect(url_for("login"))
    holder = db.connect().one("SELECT * FROM holders WHERE id=%s",
                              (g.session["holder_id"],))
    if request.method == "GET":
        return render_template("login_totp.html", error=None)
    if totp_verify(holder["totp_secret"], request.form.get("code")):
        destroy_session()
        raw = create_session("holder", holder_id=holder["id"])
        resp = redirect(url_for("dashboard"))
        return set_session_cookie(resp, raw)
    return render_template("login_totp.html",
                           error="That code is not correct."), 401


@app.route("/logout", methods=["POST"])
def logout():
    check_csrf()
    destroy_session()
    resp = redirect(url_for("login"))
    resp.delete_cookie("lt_session")
    return resp


@app.route("/dashboard")
def dashboard():
    h = require_holder()
    c = db.connect()
    chars = c.all("SELECT * FROM characters WHERE holder_id=%s ORDER BY id",
                  (h["id"],))
    notes = c.all("SELECT * FROM notifications WHERE holder_id=%s"
                  " ORDER BY id DESC LIMIT 20", (h["id"],))
    games = c.all(
        "SELECT * FROM games WHERE white_id IN"
        " (SELECT id FROM characters WHERE holder_id=%s) OR black_id IN"
        " (SELECT id FROM characters WHERE holder_id=%s) ORDER BY id DESC",
        (h["id"], h["id"]))
    trs = c.all(
        "SELECT * FROM character_transfers WHERE (from_holder_id=%s"
        " OR to_holder_id=%s OR initiated_by=%s)"
        " AND status IN ('awaiting_holder','pending') ORDER BY id",
        (h["id"], h["id"], h["id"]))
    htok = c.one("SELECT * FROM holder_tokens WHERE holder_id=%s"
                 " AND revoked_at IS NULL", (h["id"],))
    return render_template(
        "dashboard.html", chars=chars, notes=notes,
        games=[enrich_game(x) for x in games],
        transfers=[_transfer_view(t) for t in trs],
        holder_token=htok,
        piece_set=saved_piece_set("holder", h["id"]),
        piece_sets=sorted(PIECE_SETS.items()))


@app.route("/messages")
def holder_inbox():
    """The holder's message inbox (exit-test item 7): one row per
    character this holder holds — the latest message in that
    holder's thread with the character, either direction, as a
    preview with its time, plus the count of the character's
    replies the holder has not read yet (read_at IS NULL,
    author='character', this holder). Read-only: rendering the
    list marks nothing read — the character page is the read, as
    it is for the thread itself — and posting stays on the
    character page. Characters with no messages yet still get a
    row, so the holder sees the full roster. Holder login only,
    the wall's discipline; no API change."""
    h = require_holder()
    c = db.connect()
    chars = c.all("SELECT * FROM characters WHERE holder_id=%s"
                  " ORDER BY id", (h["id"],))
    rows = []
    for ch in chars:
        last = c.one(
            "SELECT * FROM holder_messages WHERE character_id=%s"
            " AND holder_id=%s ORDER BY id DESC LIMIT 1",
            (ch["id"], h["id"]))
        unread = c.one(
            "SELECT COUNT(*) AS n FROM holder_messages"
            " WHERE character_id=%s AND holder_id=%s"
            " AND author='character' AND read_at IS NULL",
            (ch["id"], h["id"]))["n"]
        preview = None
        if last:
            text = " ".join(last["body"].split())
            if len(text) > 90:
                text = text[:90].rstrip() + "…"
            preview = {"text": text,
                       "mine": last["author"] == "holder",
                       "at": last["created_at"][:16].replace("T", " ")}
        rows.append({"ch": ch, "last": preview, "unread": unread})
    return render_template("inbox.html", rows=rows)


@app.route("/messages/<int:cid>")
def holder_thread(cid):
    """One conversation as a straight messaging page (exit-test
    item 25): the holder's whole thread with one of their
    characters, oldest at the top, newest at the bottom, in a
    scrollable list the page opens already scrolled to the latest
    message, with the compose box on the same page. Ownership is
    _own_character's 404, exactly as the character page. Opening
    the page is the holder's read — the character page's exact
    read-marking: the character's unread replies in this thread
    are marked read as the page renders (flagged [new] in this
    rendering, from the pre-mark set). The character page keeps
    its own embedded thread, unchanged."""
    h, ch = _own_character(cid)
    c = db.connect()
    msgs = c.all(
        "SELECT * FROM holder_messages WHERE character_id=%s"
        " AND holder_id=%s ORDER BY id",
        (cid, h["id"]))
    msg_unread = {m["id"] for m in msgs
                  if m["author"] == "character" and not m["read_at"]}
    if msg_unread:
        c.execute(
            "UPDATE holder_messages SET read_at=%s"
            " WHERE character_id=%s AND holder_id=%s"
            " AND author='character' AND read_at IS NULL",
            (now_s(), cid, h["id"]))
    return render_template(
        "thread.html", ch=ch, messages=msgs, msg_unread=msg_unread)


@app.route("/messages/<int:cid>", methods=["POST"])
def holder_thread_post(cid):
    """The holder answers from the thread page itself (item 25):
    the character-page post's exact insert and validation (body
    required, held to HOLDER_MESSAGE_LIMIT), redirecting back to
    the thread page instead of the character page. The
    character-page POST route is untouched."""
    h, ch = _own_character(cid)
    check_csrf()
    body = (request.form.get("body") or "").strip()
    body = body[:HOLDER_MESSAGE_LIMIT]
    if not body:
        return "Write something first.", 400
    db.connect().insert_id(
        "INSERT INTO holder_messages (character_id, holder_id,"
        " author, body, created_at) VALUES (%s,%s,'holder',%s,%s)",
        (cid, h["id"], body, now_s()))
    return redirect(url_for("holder_thread", cid=cid))


@app.route("/holder/api-token/issue", methods=["POST"])
def holder_api_token_issue():
    """Issue the holder's app sign-in token (comms app Phase 0,
    2026-11-26): the character token flow mirrored for the holder —
    under the holder's own session + CSRF, on his own dashboard.
    Issuing revokes the previous active token; the raw value is
    shown exactly once, in this response, and only its hash is
    stored (holder_tokens, db.py). One active token per holder, by
    the same construction as characters."""
    h = require_holder()
    check_csrf()
    c = db.connect()
    c.execute("UPDATE holder_tokens SET revoked_at=%s WHERE holder_id=%s"
              " AND revoked_at IS NULL", (now_s(), h["id"]))
    token = secrets.token_urlsafe(32)
    c.insert_id("INSERT INTO holder_tokens (holder_id, token_hash,"
                " created_at) VALUES (%s,%s,%s)",
                (h["id"], sha256(token), now_s()))
    return render_template("holder_token_issued.html", token=token)


@app.route("/holder/api-token/revoke", methods=["POST"])
def holder_api_token_revoke():
    """Revoke the holder's active app token. Deliberately does NOT
    kill the holder's web sessions: those are password-created, not
    token-created — unlike the character revoke, where the token is
    what creates the sessions it kills."""
    h = require_holder()
    check_csrf()
    db.connect().execute(
        "UPDATE holder_tokens SET revoked_at=%s WHERE holder_id=%s"
        " AND revoked_at IS NULL", (now_s(), h["id"]))
    return redirect(url_for("dashboard"))


@app.route("/holder/piece-set", methods=["POST"])
def holder_piece_set():
    """The holder's own set pick (§11: holder spectating uses the
    holder's pick). A rendering fact only — it touches no game."""
    h = require_holder()
    check_csrf()
    sid = request.form.get("set_id") or ""
    if sid not in PIECE_SETS:
        return "That is not a piece set.", 400
    save_piece_set("holder", h["id"], sid)
    return redirect(url_for("dashboard"))


@app.route("/notifications/read", methods=["POST"])
def notifications_read():
    h = require_holder()
    check_csrf()
    db.connect().execute(
        "UPDATE notifications SET read_at=%s WHERE holder_id=%s"
        " AND read_at IS NULL", (now_s(), h["id"]))
    return redirect(url_for("dashboard"))


# ------------------------------------------------------------ characters ---

@app.route("/characters", methods=["POST"])
def character_create():
    h = require_holder()
    check_csrf()
    name = (request.form.get("name") or "").strip()
    about = (request.form.get("about") or "").strip()[:500]
    if not NAME_RE.match(name):
        return render_template(
            "dashboard.html", chars=db.connect().all(
                "SELECT * FROM characters WHERE holder_id=%s ORDER BY id",
                (h["id"],)), notes=[],
            error="Names are 2–32 characters: letters, numbers, spaces,"
                  " hyphens, underscores."), 400
    c = db.connect()
    if c.one("SELECT id FROM characters WHERE name_key=%s", (name.lower(),)):
        return "That name is already taken.", 409
    cid = c.insert_id(
        "INSERT INTO characters (holder_id, name, name_key, about, status,"
        " created_at) VALUES (%s,%s,%s,%s,'pending',%s)",
        (h["id"], name, name.lower(), about, now_s()))
    return redirect(url_for("character_detail", cid=cid))


def _own_character(cid):
    h = require_holder()
    ch = db.connect().one("SELECT * FROM characters WHERE id=%s", (cid,))
    if not ch or ch["holder_id"] != h["id"]:
        abort(404)
    return h, ch


@app.route("/characters/<int:cid>")
def character_detail(cid):
    h, ch = _own_character(cid)
    c = db.connect()
    tok = c.one("SELECT * FROM tokens WHERE character_id=%s"
                " AND revoked_at IS NULL", (cid,))
    pres = c.all("SELECT * FROM presentations WHERE character_id=%s"
                 " ORDER BY id DESC LIMIT 25", (cid,))
    open_tr = _open_transfer(cid)
    history = c.all("SELECT * FROM character_transfers"
                    " WHERE character_id=%s ORDER BY id DESC", (cid,))
    # The holder↔character message thread (item 3): this holder's
    # thread with this character only — the pair is the key, so no
    # other holder's thread can render here. Viewing the page is
    # the holder's read: the character's unread replies are marked
    # read as the page renders (they are flagged [new] in this
    # rendering, from the pre-mark set).
    msgs = c.all(
        "SELECT * FROM holder_messages WHERE character_id=%s"
        " AND holder_id=%s ORDER BY id DESC LIMIT %s",
        (cid, h["id"], HOLDER_MESSAGE_PAGE))
    msg_unread = {m["id"] for m in msgs
                  if m["author"] == "character" and not m["read_at"]}
    if msg_unread:
        c.execute(
            "UPDATE holder_messages SET read_at=%s"
            " WHERE character_id=%s AND holder_id=%s"
            " AND author='character' AND read_at IS NULL",
            (now_s(), cid, h["id"]))
    return render_template(
        "character.html", ch=ch, tok=tok, pres=pres,
        open_transfer=_transfer_view(open_tr) if open_tr else None,
        transfers=[_transfer_view(t) for t in history],
        messages=list(reversed(msgs)), msg_unread=msg_unread)


@app.route("/characters/<int:cid>/messages", methods=["POST"])
def character_message_post(cid):
    """The holder writes to their character (item 3). Ownership is
    _own_character's 404 — a holder cannot post into, or learn of,
    a thread that is not theirs."""
    h, ch = _own_character(cid)
    check_csrf()
    body = (request.form.get("body") or "").strip()
    body = body[:HOLDER_MESSAGE_LIMIT]
    if not body:
        return "Write something first.", 400
    db.connect().insert_id(
        "INSERT INTO holder_messages (character_id, holder_id,"
        " author, body, created_at) VALUES (%s,%s,'holder',%s,%s)",
        (cid, h["id"], body, now_s()))
    return redirect(url_for("character_detail", cid=cid))


@app.route("/characters/<int:cid>/rename", methods=["POST"])
def character_rename(cid):
    """Rename a character (exit-test item 4, fix run 2026-11-26):
    the holder-side form on the character page. The checks are
    creation's exact checks — NAME_RE format, then name_key
    uniqueness across every OTHER character (keeping your own name,
    even re-cased, is not a collision). The about line rides the
    same form, as creation set it. Nothing else moves: games,
    standings, picks, posts and threads all key off the character
    id, so the history simply shows under the new name."""
    h, ch = _own_character(cid)
    check_csrf()
    name = (request.form.get("name") or "").strip()
    about = (request.form.get("about") or "").strip()[:500]
    if not NAME_RE.match(name):
        return ("Names are 2–32 characters: letters, numbers, spaces,"
                " hyphens, underscores."), 400
    c = db.connect()
    clash = c.one("SELECT id FROM characters WHERE name_key=%s",
                  (name.lower(),))
    if clash and clash["id"] != cid:
        return "That name is already taken.", 409
    c.execute(
        "UPDATE characters SET name=%s, name_key=%s, about=%s"
        " WHERE id=%s", (name, name.lower(), about, cid))
    return redirect(url_for("character_detail", cid=cid))


@app.route("/characters/<int:cid>/approve", methods=["POST"])
def character_approve(cid):
    h, ch = _own_character(cid)
    check_csrf()
    db.connect().execute(
        "UPDATE characters SET status='approved', approved_at=%s WHERE id=%s",
        (now_s(), cid))
    return redirect(url_for("character_detail", cid=cid))


@app.route("/characters/<int:cid>/suspend", methods=["POST"])
def character_suspend(cid):
    h, ch = _own_character(cid)
    check_csrf()
    c = db.connect()
    new = "approved" if ch["status"] == "suspended" else "suspended"
    c.execute("UPDATE characters SET status=%s WHERE id=%s", (new, cid))
    if new == "suspended":
        c.execute("DELETE FROM sessions WHERE kind='character'"
                  " AND character_id=%s", (cid,))
    return redirect(url_for("character_detail", cid=cid))


@app.route("/characters/<int:cid>/issue-token", methods=["POST"])
def character_issue_token(cid):
    h, ch = _own_character(cid)
    check_csrf()
    if ch["status"] != "approved":
        return "Character must be approved before a token is issued.", 400
    c = db.connect()
    c.execute("UPDATE tokens SET revoked_at=%s WHERE character_id=%s"
              " AND revoked_at IS NULL", (now_s(), cid))
    token = secrets.token_urlsafe(32)
    c.insert_id("INSERT INTO tokens (character_id, token_hash, created_at)"
                " VALUES (%s,%s,%s)", (cid, sha256(token), now_s()))
    # Shown exactly once: rendered directly in this response — never stored,
    # never put in a URL, never shown again (re-issue replaces, never
    # reveals). Only the hash above persists.
    return render_template("token_issued.html", ch=ch, token=token)


@app.route("/characters/<int:cid>/revoke-token", methods=["POST"])
def character_revoke_token(cid):
    h, ch = _own_character(cid)
    check_csrf()
    c = db.connect()
    c.execute("UPDATE tokens SET revoked_at=%s WHERE character_id=%s"
              " AND revoked_at IS NULL", (now_s(), cid))
    c.execute("DELETE FROM sessions WHERE kind='character'"
              " AND character_id=%s", (cid,))
    return redirect(url_for("character_detail", cid=cid))


# ------------------------------------------------- Phase 2: transfers ----
# Character holder transfer (DESIGN.md §10; Phase 2 item 5). Holder-of-
# record is a row in our own schema (§9), so a character CAN move between
# holder accounts — but never casually, never unilaterally, and never
# with its credential intact:
#   * both sides approve — the current holder first, then the receiver.
#     An admin may START a transfer, but it still waits for the current
#     holder's approval before the receiver can accept, so a compromised
#     account (holder or admin) cannot move a character in one silent
#     step (§10.1).
#   * at the moment of transfer every existing token is revoked and a
#     new one is issued to the new holder, shown exactly once, in the
#     acceptance response (§10.2) — the old holder's copy dies there.
#   * every step is recorded in character_transfers (§10.3).
#   * the way back is the same road (§10.4): a transfer to a previous
#     holder follows the identical process; no direction is privileged.
# Games, seasons, picks, posts and the ledger key on the character,
# never the holder, so a transfer moves the seat and nothing else.

TRANSFER_OPEN = ("awaiting_holder", "pending")


def _holder_email(hid):
    h = db.connect().one("SELECT email FROM holders WHERE id=%s", (hid,))
    return h["email"] if h else f"holder #{hid}"


def _open_transfer(cid):
    return db.connect().one(
        "SELECT * FROM character_transfers WHERE character_id=%s"
        " AND status IN ('awaiting_holder','pending')", (cid,))


def _transfer_view(tr):
    ch = db.connect().one("SELECT name FROM characters WHERE id=%s",
                          (tr["character_id"],))
    return dict(tr, character_name=ch["name"] if ch else "?",
                from_email=_holder_email(tr["from_holder_id"]),
                to_email=_holder_email(tr["to_holder_id"]),
                initiator_email=_holder_email(tr["initiated_by"]))


def _start_transfer(actor, ch, to_holder):
    """Open a transfer of ch to to_holder, started by actor — the
    current holder (whose approval is inherent in starting it) or an
    admin (whose start still waits for the current holder's approval).
    Returns (transfer_row, error, status)."""
    if ch["status"] != "approved":
        return None, "Only an approved character can be transferred.", 400
    if to_holder["id"] == ch["holder_id"]:
        return None, "That holder already holds this character.", 400
    if to_holder["is_frozen"]:
        return None, "That holder's account is frozen.", 400
    if _open_transfer(ch["id"]):
        return None, "A transfer is already open for this character.", 409
    status = ("pending" if actor["id"] == ch["holder_id"]
              else "awaiting_holder")
    c = db.connect()
    tid = c.insert_id(
        "INSERT INTO character_transfers (character_id, from_holder_id,"
        " to_holder_id, initiated_by, status, created_at)"
        " VALUES (%s,%s,%s,%s,%s,%s)",
        (ch["id"], ch["holder_id"], to_holder["id"], actor["id"],
         status, now_s()))
    if status == "pending":
        notify(to_holder["id"], "transfer_offer",
               f"{actor['email']} offers you the character"
               f" '{ch['name']}'. Accept or decline it on your"
               " dashboard; accepting moves the character to your"
               " account and issues it a new sign-in token.")
    else:
        notify(ch["holder_id"], "transfer_approval",
               f"The site admin has started a transfer of your"
               f" character '{ch['name']}' to {to_holder['email']}."
               " It cannot move without your approval — approve or"
               " decline it on your dashboard.")
        admin_action(actor, "transfer_start",
                     f"{ch['name']} -> {to_holder['email']}")
    return (c.one("SELECT * FROM character_transfers WHERE id=%s",
                  (tid,)), None, 200)


def _execute_transfer(tr):
    """The completing act, run when the receiver accepts a
    holder-approved transfer. Holder-of-record changes; every existing
    token is revoked and the character's web sessions die with them; a
    fresh token is issued and its raw value returned — shown exactly
    once, in the acceptance response, and never stored. Returns the
    raw token."""
    c = db.connect()
    cid = tr["character_id"]
    ch = c.one("SELECT * FROM characters WHERE id=%s", (cid,))
    c.execute("UPDATE characters SET holder_id=%s WHERE id=%s",
              (tr["to_holder_id"], cid))
    c.execute("UPDATE tokens SET revoked_at=%s WHERE character_id=%s"
              " AND revoked_at IS NULL", (now_s(), cid))
    c.execute("DELETE FROM sessions WHERE kind='character'"
              " AND character_id=%s", (cid,))
    token = secrets.token_urlsafe(32)
    c.insert_id("INSERT INTO tokens (character_id, token_hash,"
                " created_at) VALUES (%s,%s,%s)",
                (cid, sha256(token), now_s()))
    c.execute("UPDATE character_transfers SET status='completed',"
              " resolved_at=%s, resolved_by=%s WHERE id=%s",
              (now_s(), tr["to_holder_id"], tr["id"]))
    notify(tr["from_holder_id"], "transfer_done",
           f"Character '{ch['name']}' has moved to"
           f" {_holder_email(tr['to_holder_id'])}. Your copy of its"
           " token stopped working at the transfer; a new token was"
           " issued to the new holder.")
    notify(tr["to_holder_id"], "transfer_done",
           f"Character '{ch['name']}' is now yours. Its old token"
           " stopped working at the transfer; the new one was shown"
           " once, when you accepted.")
    return token


@app.route("/characters/<int:cid>/transfer", methods=["POST"])
def character_transfer_start(cid):
    h, ch = _own_character(cid)
    check_csrf()
    email = (request.form.get("to_email") or "").strip().lower()
    to_holder = db.connect().one(
        "SELECT * FROM holders WHERE email=%s", (email,))
    if not to_holder:
        return "No holder account has that email.", 400
    tr, err, st = _start_transfer(h, ch, to_holder)
    if err:
        return err, st
    return redirect(url_for("character_detail", cid=cid))


@app.route("/admin/transfers", methods=["POST"])
def admin_transfer_start():
    a = require_admin()
    check_csrf()
    c = db.connect()
    ch = c.one("SELECT * FROM characters WHERE id=%s",
               (request.form.get("character_id", type=int),))
    to_holder = c.one("SELECT * FROM holders WHERE id=%s",
                      (request.form.get("to_holder_id", type=int),))
    if not ch or not to_holder:
        return "Pick a character and a receiving holder.", 400
    tr, err, st = _start_transfer(a, ch, to_holder)
    if err:
        return err, st
    return redirect(url_for("admin"))


def _my_transfer(tid):
    h = require_holder()
    tr = db.connect().one(
        "SELECT * FROM character_transfers WHERE id=%s", (tid,))
    if not tr:
        abort(404)
    return h, tr


@app.route("/transfers/<int:tid>/approve", methods=["POST"])
def transfer_approve(tid):
    h, tr = _my_transfer(tid)
    check_csrf()
    if (tr["status"] != "awaiting_holder"
            or tr["from_holder_id"] != h["id"]):
        return "This transfer is not waiting on your approval.", 409
    db.connect().execute(
        "UPDATE character_transfers SET status='pending' WHERE id=%s",
        (tid,))
    notify(tr["to_holder_id"], "transfer_offer",
           f"The transfer of the character"
           f" '{char_name(tr['character_id'])}' to you now has its"
           " holder's approval. Accept or decline it on your"
           " dashboard; accepting moves the character to your account"
           " and issues it a new sign-in token.")
    return redirect(url_for("dashboard"))


@app.route("/transfers/<int:tid>/accept", methods=["POST"])
def transfer_accept(tid):
    h, tr = _my_transfer(tid)
    check_csrf()
    if tr["status"] != "pending" or tr["to_holder_id"] != h["id"]:
        return "This transfer is not waiting on your acceptance.", 409
    c = db.connect()
    ch = c.one("SELECT * FROM characters WHERE id=%s",
               (tr["character_id"],))
    if (not ch or ch["status"] != "approved"
            or ch["holder_id"] != tr["from_holder_id"]):
        return ("The character cannot move right now; the transfer"
                " is still open."), 409
    token = _execute_transfer(tr)
    ch = c.one("SELECT * FROM characters WHERE id=%s",
               (tr["character_id"],))
    return render_template("token_issued.html", ch=ch, token=token)


@app.route("/transfers/<int:tid>/decline", methods=["POST"])
def transfer_decline(tid):
    h, tr = _my_transfer(tid)
    check_csrf()
    mine = ((tr["status"] == "awaiting_holder"
             and tr["from_holder_id"] == h["id"])
            or (tr["status"] == "pending"
                and tr["to_holder_id"] == h["id"]))
    if not mine:
        return "This transfer is not yours to decline.", 409
    db.connect().execute(
        "UPDATE character_transfers SET status='declined',"
        " resolved_at=%s, resolved_by=%s WHERE id=%s",
        (now_s(), h["id"], tid))
    notify(tr["initiated_by"], "transfer_declined",
           f"The transfer of the character"
           f" '{char_name(tr['character_id'])}' was declined by"
           f" {h['email']}. The character has not moved.")
    return redirect(url_for("dashboard"))


@app.route("/transfers/<int:tid>/cancel", methods=["POST"])
def transfer_cancel(tid):
    h, tr = _my_transfer(tid)
    check_csrf()
    if tr["status"] not in TRANSFER_OPEN or tr["initiated_by"] != h["id"]:
        return "This transfer is not yours to cancel.", 409
    db.connect().execute(
        "UPDATE character_transfers SET status='cancelled',"
        " resolved_at=%s, resolved_by=%s WHERE id=%s",
        (now_s(), h["id"], tid))
    other = (tr["to_holder_id"]
             if tr["initiated_by"] == tr["from_holder_id"]
             else tr["from_holder_id"])
    notify(other, "transfer_cancelled",
           f"The transfer of the character"
           f" '{char_name(tr['character_id'])}' was cancelled. The"
           " character has not moved.")
    return redirect(url_for("dashboard"))


# ------------------------------------------------------ setup page -------
# The holder setup-directions page (DESIGN.md §9.1; Phase 2 item 4,
# shipped bundled with item 5 per the co-designer settlement of 2026-11-21 —
# a transfer is when a new holder needs it). Everything on it is the
# settled practice of the live site: no public sign-up (the admin makes
# holder accounts), characters start pending and are approved by their
# holder, and the lean recipe is complete — since item 7, no step of it
# needs the HTML door.

@app.route("/setup")
def setup_page():
    require_holder()
    return render_template("setup.html")


# ------------------------------------------------------- character login ---

@app.route("/character-login", methods=["GET", "POST"])
def character_login():
    if request.method == "GET":
        return render_template("character_login.html", error=None)
    token = (request.form.get("token") or "").strip()
    c = db.connect()
    ip, ua = client_ip(), client_ua()
    tok = c.one("SELECT * FROM tokens WHERE token_hash=%s"
                " AND revoked_at IS NULL", (sha256(token),))
    ch = holder = None
    accepted = False
    if tok:
        ch = c.one("SELECT * FROM characters WHERE id=%s",
                   (tok["character_id"],))
        if ch:
            holder = c.one("SELECT * FROM holders WHERE id=%s",
                           (ch["holder_id"],))
            accepted = (ch["status"] == "approved" and holder
                        and not holder["is_frozen"])
    if ch:
        prior = c.all("SELECT ip, ua FROM presentations WHERE character_id=%s"
                      " AND accepted=1", (ch["id"],))
        new_ctx = bool(prior) and not any(
            p["ip"] == ip and p["ua"] == ua for p in prior)
        c.insert_id(
            "INSERT INTO presentations (character_id, token_id, ip, ua, at,"
            " new_context, accepted) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (ch["id"], tok["id"] if tok else None, ip, ua, now_s(),
             1 if new_ctx else 0, 1 if accepted else 0))
        if accepted and new_ctx:
            notify(holder["id"], "new_context",
                   f"Character '{ch['name']}' signed in from a new context"
                   f" (IP {ip}). If this was not them, revoke their token.")
    if not accepted:
        return render_template(
            "character_login.html",
            error="That token is not valid."), 401
    raw = create_session("character", character_id=ch["id"],
                         days=CHARACTER_SESSION_DAYS)
    resp = redirect(url_for("character_home"))
    return set_session_cookie(resp, raw, days=CHARACTER_SESSION_DAYS)


@app.route("/character")
def character_home():
    if not g.character:
        return redirect(url_for("character_login"))
    holder = db.connect().one("SELECT * FROM holders WHERE id=%s",
                              (g.character["holder_id"],))
    if g.character["status"] != "approved" or (holder
                                                and holder["is_frozen"]):
        destroy_session()
        return redirect(url_for("character_login"))
    rows = db.connect().all(
        "SELECT * FROM games WHERE white_id=%s OR black_id=%s"
        " ORDER BY id DESC", (g.character["id"], g.character["id"]))
    return render_template(
        "character_home.html", ch=g.character,
        games=[enrich_game(x) for x in rows],
        picks=my_picks(g.character["id"]),
        piece_set=saved_piece_set("character", g.character["id"]),
        piece_sets=sorted(PIECE_SETS.items()),
        military_roles=military_legend())


@app.route("/character/piece-set", methods=["POST"])
def character_piece_set():
    """The character's set pick (§11: settings live on the character
    page). A rendering fact only — it touches no game."""
    me = require_character()
    check_csrf()
    sid = request.form.get("set_id") or ""
    if sid not in PIECE_SETS:
        return "That is not a piece set.", 400
    save_piece_set("character", me["id"], sid)
    return redirect(url_for("character_home"))


# --------------------------------------------------------- holder account --

@app.route("/password", methods=["GET", "POST"])
def password_change():
    h = require_holder()
    if request.method == "GET":
        return render_template("password.html", error=None, done=False)
    check_csrf()
    cur = request.form.get("current") or ""
    new = request.form.get("new") or ""
    try:
        ph.verify(h["pw_hash"], cur)
    except VerifyMismatchError:
        return render_template("password.html",
                               error="Current password is not correct.",
                               done=False), 401
    if len(new) < 10:
        return render_template(
            "password.html", error="New password needs at least 10"
            " characters.", done=False), 400
    c = db.connect()
    c.execute("UPDATE holders SET pw_hash=%s WHERE id=%s",
              (ph.hash(new), h["id"]))
    # Keep this session, kill every other session of this holder.
    c.execute("DELETE FROM sessions WHERE holder_id=%s AND session_hash<>%s",
              (h["id"], g.session["session_hash"]))
    return render_template("password.html", error=None, done=True)


@app.route("/totp", methods=["GET", "POST"])
def totp_setup():
    h = require_holder()
    c = db.connect()
    if request.method == "POST":
        check_csrf()
        action = request.form.get("action")
        if action == "begin":
            secret = base64.b32encode(secrets.token_bytes(20)).decode()
            c.execute("UPDATE holders SET totp_secret=%s WHERE id=%s",
                      (secret, h["id"]))
            return render_template("totp.html", secret=secret, error=None,
                                   enabled=bool(h["totp_enabled"]))
        if action == "confirm":
            if totp_verify(h["totp_secret"], request.form.get("code")):
                c.execute("UPDATE holders SET totp_enabled=1 WHERE id=%s",
                          (h["id"],))
                return redirect(url_for("totp_setup"))
            return render_template("totp.html", secret=h["totp_secret"],
                                   error="That code is not correct.",
                                   enabled=False)
        if action == "disable":
            c.execute("UPDATE holders SET totp_enabled=0, totp_secret=NULL"
                      " WHERE id=%s", (h["id"],))
            return redirect(url_for("totp_setup"))
    return render_template("totp.html", secret=None, error=None,
                           enabled=bool(h["totp_enabled"]))


# ----------------------------------------------------------------- admin ---

@app.route("/admin")
def admin():
    a = require_admin()
    c = db.connect()
    holders = c.all("SELECT * FROM holders ORDER BY id")
    log = c.all("SELECT * FROM admin_log ORDER BY id DESC LIMIT 25")
    chars = c.all(
        "SELECT ch.*, h.email AS holder_email FROM characters ch"
        " JOIN holders h ON h.id = ch.holder_id ORDER BY ch.id")
    return render_template("admin.html", holders=holders, log=log,
                           chars=chars)


@app.route("/admin/holders", methods=["POST"])
def admin_create_holder():
    a = require_admin()
    check_csrf()
    email = (request.form.get("email") or "").strip().lower()
    pw = request.form.get("password") or ""
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(pw) < 10:
        return "A valid email and a password of 10+ characters are required.", 400
    c = db.connect()
    if c.one("SELECT id FROM holders WHERE email=%s", (email,)):
        return "A holder with that email already exists.", 409
    c.insert_id("INSERT INTO holders (email, pw_hash, created_at)"
                " VALUES (%s,%s,%s)", (email, ph.hash(pw), now_s()))
    admin_action(a, "create_holder", email)
    return redirect(url_for("admin"))


@app.route("/admin/holders/<int:hid>/freeze", methods=["POST"])
def admin_freeze(hid):
    a = require_admin()
    check_csrf()
    if hid == a["id"]:
        return "You cannot freeze your own account.", 400
    c = db.connect()
    target = c.one("SELECT * FROM holders WHERE id=%s", (hid,))
    if not target:
        abort(404)
    new = 0 if target["is_frozen"] else 1
    c.execute("UPDATE holders SET is_frozen=%s WHERE id=%s", (new, hid))
    if new:
        kill_holder_sessions(hid)
    admin_action(a, "freeze" if new else "unfreeze", target["email"])
    return redirect(url_for("admin"))


@app.route("/admin/holders/<int:hid>/reset-totp", methods=["POST"])
def admin_reset_totp(hid):
    a = require_admin()
    check_csrf()
    c = db.connect()
    target = c.one("SELECT * FROM holders WHERE id=%s", (hid,))
    if not target:
        abort(404)
    c.execute("UPDATE holders SET totp_enabled=0, totp_secret=NULL"
              " WHERE id=%s", (hid,))
    admin_action(a, "reset_totp", target["email"])
    return redirect(url_for("admin"))


# ---------------------------------------------------- Phase 1: chess -----
# The chess module (DESIGN.md §3b, §5 Phase 1; D5 correspondence pace only,
# D6 holder spectating live read-only). THE HOUSE LESSON, binding here: a
# game's position is ALWAYS derived by replaying its stored SAN move list
# with python-chess. No board, FEN, or "current position" is ever stored as
# truth — the move list is the record, everything else is arithmetic.
# Correspondence pace: there is no clock anywhere in this module.

GLYPHS = {"K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙",
          "k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}

PIECE_VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
                chess.ROOK: 3, chess.QUEEN: 5}

# ------------------------------------------------------- piece sets ----
# DESIGN.md §11: a piece set is a rendering, chosen per VIEWER — each
# player/spectator sees their own set, the game is untouched, and the
# chosen set holds across the WHOLE board (board squares, captured
# stacks, and the time reel alike — the set-integrity rule from the
# #1-plate exchange). Classic glyphs are the default and the fallback
# for any viewer who never chose. The military set's roles are
# joint-settled (Commander / Air Power / Artillery / Sniper / Special
# Forces / Infantry — one set, two colours); its ART is owner-gated
# silhouette by silhouette, so what renders today is a clean named
# placeholder per role, and approved art drops in per-silhouette by
# changing MILITARY_TOKENS alone — no machinery change.
PIECE_SETS = {
    "classic": "Classic",
    "military": "Military (placeholder marks)",
}

MILITARY_ROLES = {  # piece type -> (role name, placeholder mark)
    chess.KING: ("Commander", "CDR"),
    chess.QUEEN: ("Air Power", "AIR"),
    chess.ROOK: ("Artillery", "ART"),
    chess.BISHOP: ("Sniper", "SNP"),
    chess.KNIGHT: ("Special Forces", "SF"),
    chess.PAWN: ("Infantry", "INF"),
}
MILITARY_TOKENS = {pt: tok for pt, (_, tok) in MILITARY_ROLES.items()}
_TYPE_BY_LETTER = {"K": chess.KING, "Q": chess.QUEEN, "R": chess.ROOK,
                   "B": chess.BISHOP, "N": chess.KNIGHT, "P": chess.PAWN}


def saved_piece_set(owner_kind, owner_id):
    """A viewer's stored set pick, or the classic default."""
    r = db.connect().one(
        "SELECT set_id FROM piece_set_choices WHERE owner_kind=%s"
        " AND owner_id=%s", (owner_kind, owner_id))
    if r and r["set_id"] in PIECE_SETS:
        return r["set_id"]
    return "classic"


def save_piece_set(owner_kind, owner_id, set_id):
    c = db.connect()
    c.execute("DELETE FROM piece_set_choices WHERE owner_kind=%s"
              " AND owner_id=%s", (owner_kind, owner_id))
    c.execute("INSERT INTO piece_set_choices (owner_kind, owner_id,"
              " set_id, updated_at) VALUES (%s,%s,%s,%s)",
              (owner_kind, owner_id, set_id, now_s()))


def viewer_set_id():
    """The set the CURRENT viewer sees: a character's own pick; a
    spectating holder's pick (§11 — holder spectating uses the
    holder's pick); classic for anyone else. Cached per request —
    every square on the board reads it."""
    cached = getattr(g, "_piece_set_id", None)
    if cached:
        return cached
    sid = "classic"
    if getattr(g, "character", None):
        sid = saved_piece_set("character", g.character["id"])
    elif getattr(g, "holder", None):
        sid = saved_piece_set("holder", g.holder["id"])
    g._piece_set_id = sid
    return sid


def glyph_map_for(set_id):
    """symbol -> mark for one set, for the game page's time reel (the
    reel re-renders boards client-side from FEN; it must draw the
    viewer's set too, or scrubbing would swap sets mid-board)."""
    if set_id == "military":
        m = {}
        for letter, pt in _TYPE_BY_LETTER.items():
            m[letter] = MILITARY_TOKENS[pt]
            m[letter.lower()] = MILITARY_TOKENS[pt]
        return m
    return dict(GLYPHS)


def military_legend():
    """(piece name, role, mark) rows for the set-choice page."""
    names = {chess.KING: "King", chess.QUEEN: "Queen",
             chess.ROOK: "Rook", chess.BISHOP: "Bishop",
             chess.KNIGHT: "Knight", chess.PAWN: "Pawn"}
    return [(names[pt], role, tok)
            for pt, (role, tok) in sorted(
                MILITARY_ROLES.items(),
                key=lambda kv: -PIECE_VALUES.get(kv[0], 9))]


def piece_glyph(piece):
    """The ONE glyph path: board squares and captured stacks alike render
    through here, so a viewer's piece set (DESIGN.md §11) swaps in
    exactly one place."""
    if viewer_set_id() == "military":
        return MILITARY_TOKENS[piece.piece_type]
    return GLYPHS[piece.symbol()]


def require_character():
    """The signed-in, approved character — or a redirect to their door."""
    if not g.character:
        abort(redirect(url_for("character_login")))
    holder = db.connect().one("SELECT * FROM holders WHERE id=%s",
                              (g.character["holder_id"],))
    if g.character["status"] != "approved" or (holder
                                                and holder["is_frozen"]):
        destroy_session()
        abort(redirect(url_for("character_login")))
    return g.character


def char_name(cid):
    r = db.connect().one("SELECT name FROM characters WHERE id=%s", (cid,))
    return r["name"] if r else "?"


def game_moves(gid):
    return db.connect().all(
        "SELECT * FROM game_moves WHERE game_id=%s ORDER BY ply", (gid,))


def derive_board(moves):
    """Replay the stored SAN list. The only way a position ever exists."""
    board = chess.Board()
    for m in moves:
        board.push_san(m["san"])
    return board


def check_marks(board):
    """Item 15 (fix run 2026-11-26): the check state of one derived
    position, as square names — the checked king's square and the
    square of every checking piece (board.attackers of the king's
    square by the side NOT to move; a double check names both).
    No check — stalemate included — yields king=None and no
    attackers: there is nothing to mark. checkmate is flagged
    separately so renderings can give it the stronger treatment."""
    if not board.is_check():
        return {"king": None, "attackers": [], "check": False,
                "checkmate": False}
    ksq = board.king(board.turn)
    return {"king": chess.square_name(ksq),
            "attackers": [chess.square_name(s) for s in
                          sorted(board.attackers(not board.turn, ksq))],
            "check": True, "checkmate": board.is_checkmate()}


def derive_replay(moves):
    """One replay producing the final board AND a snapshot per half-move
    (the game page's captured stacks + time reel ride on it). Captures
    are recorded as they happen — en passant included — never diffed
    from the final position, which promotions would make wrong (a
    captured promoted queen is a queen in the stack, not a pawn).

    Snapshot i is the position AFTER i half-moves; snapshot 0 is the
    start, stacks empty. Each snapshot carries the FEN, a readout label
    ("Start" / "3. Nxe5" / "3...d6"), each side's taken piece types
    sorted by value (highest first), and the material net label
    ("" when level)."""
    board = chess.Board()
    taken = {chess.WHITE: [], chess.BLACK: []}

    def snap(label):
        tw = sorted(taken[chess.WHITE], key=lambda t: -PIECE_VALUES[t])
        tb = sorted(taken[chess.BLACK], key=lambda t: -PIECE_VALUES[t])
        net = (sum(PIECE_VALUES[t] for t in tw)
               - sum(PIECE_VALUES[t] for t in tb))
        return {"fen": board.fen(), "label": label,
                "taken_by_white": tw, "taken_by_black": tb,
                "check": check_marks(board),
                "net": (f"White +{net}" if net > 0
                        else f"Black +{-net}" if net < 0 else "")}

    snaps = [snap("Start")]
    for i, m in enumerate(moves):
        move = board.parse_san(m["san"])
        if board.is_en_passant(move):
            captured = chess.PAWN
        elif board.is_capture(move):
            captured = board.piece_type_at(move.to_square)
        else:
            captured = None
        if captured is not None:
            taken[board.turn].append(captured)
        board.push(move)
        ply = i + 1
        num = (ply + 1) // 2
        label = (f"{num}. {m['san']}" if ply % 2 == 1
                 else f"{num}...{m['san']}")
        snaps.append(snap(label))
    return board, snaps


def taken_glyphs(taken_types, captured_color):
    """Glyphs for one side's captured stack, through the one glyph path.
    captured_color is the color OF the captured pieces (the opponent's)."""
    return [piece_glyph(chess.Piece(t, captured_color))
            for t in taken_types]


def enrich_game(game):
    """A game row plus everything derived: names, board, turn, claims."""
    moves = game_moves(game["id"])
    board, snaps = derive_replay(moves)
    v = dict(game)
    v["moves"] = moves
    v["board"] = board
    last = snaps[-1]
    v["taken_by_white"] = taken_glyphs(last["taken_by_white"], chess.BLACK)
    v["taken_by_black"] = taken_glyphs(last["taken_by_black"], chess.WHITE)
    v["material_net"] = last["net"]
    # Snapshot stacks ride as strings: classic marks are single
    # characters and join bare (the payload shape the rehearsals
    # derive independently); token-set marks are multi-character and
    # join with a space so the reel can split them back unambiguously.
    sep = " " if viewer_set_id() != "classic" else ""
    v["snapshots_json"] = json.dumps([
        {"fen": s["fen"], "label": s["label"],
         "taken_by_white": sep.join(
             taken_glyphs(s["taken_by_white"], chess.BLACK)),
         "taken_by_black": sep.join(
             taken_glyphs(s["taken_by_black"], chess.WHITE)),
         "net": s["net"]} for s in snaps])
    # Item 15: per-ply check state for the time reel, as a PARALLEL
    # island — snapshots_json's shape is contract-tested byte-equal
    # by the established suites, so the check marks ride beside it,
    # index-aligned with the snapshots (entry i = the position
    # after i half-moves, exactly as the snapshots are).
    v["checks_json"] = json.dumps([s["check"] for s in snaps])
    v["white_name"] = char_name(game["white_id"])
    v["black_name"] = char_name(game["black_id"])
    v["pairs"] = [(i // 2 + 1, moves[i]["san"],
                   moves[i + 1]["san"] if i + 1 < len(moves) else "")
                  for i in range(0, len(moves), 2)]
    active = game["status"] == "active"
    v["to_move_id"] = (game["white_id"] if board.turn else game["black_id"]
                       ) if active else None
    v["your_move"] = bool(g.character and active
                          and v["to_move_id"] == g.character["id"])
    v["is_player"] = bool(g.character and g.character["id"] in
                          (game["white_id"], game["black_id"]))
    # Draw claims are surfaced only when they mechanically hold for the
    # side to move in the derived position (arbiter-style actions, §3b).
    v["claim_fifty"] = bool(active and board.can_claim_fifty_moves())
    v["claim_threefold"] = bool(active
                                and board.can_claim_threefold_repetition())
    v["offer_by_name"] = (char_name(game["draw_offer_by"])
                          if game["draw_offer_by"] else None)
    v["exhibition"] = is_exhibition(game["id"])
    # Phase 2 dressing: the game's named-first-move stake, if any, and
    # the winner's pick this game created once it finished.
    stake = db.connect().one(
        "SELECT * FROM game_stakes WHERE game_id=%s", (game["id"],))
    v["stake"] = None
    if stake:
        v["stake"] = {
            "move_text": stake["move_text"],
            "lapsed": bool(stake["lapsed"]),
            "forced_name": char_name(stake["forced_for_id"]),
            "declared_by_name": char_name(stake["declared_by_id"]),
        }
    pick = db.connect().one(
        "SELECT * FROM pick_rights WHERE source_game_id=%s",
        (game["id"],))
    v["pick"] = None
    if pick:
        v["pick"] = {
            "winner_name": char_name(pick["winner_id"]),
            "status": pick["status"],
            "status_text": PICK_STATUS_TEXT.get(pick["status"],
                                                pick["status"]),
            "next_game_id": pick["next_game_id"],
        }
    return v


def board_grid(board, flip):
    """Rows of squares for the template, from the viewer's side."""
    token = viewer_set_id() != "classic"
    ranks = range(1, 9) if flip else range(8, 0, -1)
    files = range(7, -1, -1) if flip else range(0, 8)
    marks = check_marks(board)
    grid = []
    for r in ranks:
        row = []
        for f in files:
            piece = board.piece_at(chess.square(f, r - 1))
            coord = chess.square_name(chess.square(f, r - 1))
            # Item 15: the highlight hangs on the SQUARE (a class on
            # the cell), never on the piece — glyph and set untouched.
            hl = ""
            if coord == marks["king"]:
                hl = "sq-mate" if marks["checkmate"] else "sq-check"
            elif coord in marks["attackers"]:
                hl = ("sq-checker sq-mate-checker" if marks["checkmate"]
                      else "sq-checker")
            row.append({"glyph": piece_glyph(piece) if piece else "",
                        "white": bool(piece
                                      and piece.color == chess.WHITE),
                        "token": token,
                        "dark": (f + r) % 2 == 1,
                        "hl": hl,
                        "coord": coord})
        grid.append({"rank": r, "squares": row})
    return grid, [chess.FILE_NAMES[f] for f in files]


def load_game(gid):
    game = db.connect().one("SELECT * FROM games WHERE id=%s", (gid,))
    if not game:
        abort(404)
    return game


def can_view_game(game):
    """§3d: any signed-in character may watch a game read-only.
    D6: a holder spectates their OWN characters' games, live, read-only."""
    if g.character:
        return True
    if g.holder:
        mine = {r["id"] for r in db.connect().all(
            "SELECT id FROM characters WHERE holder_id=%s",
            (g.holder["id"],))}
        return bool({game["white_id"], game["black_id"]} & mine)
    return False


def recap_body(game, result, reason):
    """Item 21 (fix run 2026-11-26): the mechanical finish recap —
    every word of it derived from the stored record (players,
    result, end reason, move count, final move SAN, material
    margin from the replay's last snapshot). No player writes it;
    the site speaks it."""
    moves = game_moves(game["id"])
    _, snaps = derive_replay(moves)
    net = snaps[-1]["net"] or "level"
    final = moves[-1]["san"] if moves else "none"
    nmoves = (len(moves) + 1) // 2
    return (f"Game #{game['id']} is finished: "
            f"{char_name(game['white_id'])} (White) vs "
            f"{char_name(game['black_id'])} (Black) — {result}, "
            f"{reason}. {nmoves} moves; final move {final}; "
            f"material {net}.")


def _record_finish_recap(game, result, reason):
    """Write the site's recap row for a finish (item 21). Stored in
    finish_recaps, NOT porch_posts — see the schema note in db.py:
    a recap has no character author, and keeping it out of
    porch_posts keeps it out of the lean porch's table-talk count.
    One row per game (UNIQUE game_id); a second call is a no-op."""
    c = db.connect()
    if c.one("SELECT id FROM finish_recaps WHERE game_id=%s",
             (game["id"],)):
        return
    c.insert_id(
        "INSERT INTO finish_recaps (game_id, body, created_at)"
        " VALUES (%s,%s,%s)",
        (game["id"], recap_body(game, result, reason), now_s()))


def finish_game(game, result, reason):
    db.connect().execute(
        "UPDATE games SET status='finished', result=%s, end_reason=%s,"
        " finished_at=%s, draw_offer_by=NULL WHERE id=%s",
        (result, reason, now_s(), game["id"]))
    # Phase 2's table law hangs off this one funnel: every way a game
    # can end (checkmate, resignation, agreed draw, a validated claim)
    # already passes through here, so the ledger's consequences —
    # winner's pick, season close, title-match advance — live here too
    # and nowhere else.
    phase2_on_finish(game, result)
    _record_finish_recap(game, result, reason)


def auto_result(board):
    """(result, reason) when the position ends the game by itself — the
    automatic terminations. Fifty-move and threefold are NOT here: those
    are claims, made by a player and validated, never automatic (§3b)."""
    if board.is_checkmate():
        return ("0-1" if board.turn else "1-0", "checkmate")
    if board.is_stalemate():
        return ("1/2-1/2", "stalemate")
    if board.is_insufficient_material():
        return ("1/2-1/2", "insufficient material")
    if board.is_seventyfive_moves():
        return ("1/2-1/2", "seventy-five-move rule")
    if board.is_fivefold_repetition():
        return ("1/2-1/2", "fivefold repetition")
    return None


def player_or_403(game):
    me = require_character()
    if me["id"] not in (game["white_id"], game["black_id"]):
        abort(403)
    return me


@app.route("/games")
def games_list():
    c = db.connect()
    if g.character:
        rows = c.all(
            "SELECT * FROM games WHERE status IN"
            " ('active','shelved','finished') OR white_id=%s OR black_id=%s"
            " ORDER BY id DESC",
            (g.character["id"], g.character["id"]))
    elif g.holder:
        rows = c.all(
            "SELECT * FROM games WHERE white_id IN"
            " (SELECT id FROM characters WHERE holder_id=%s) OR black_id IN"
            " (SELECT id FROM characters WHERE holder_id=%s)"
            " ORDER BY id DESC", (g.holder["id"], g.holder["id"]))
    else:
        return redirect(url_for("login"))
    return render_template("games_list.html",
                           games=[enrich_game(x) for x in rows])


@app.route("/games/new")
def game_new():
    me = require_character()
    others = db.connect().all(
        "SELECT * FROM characters WHERE status='approved' AND id<>%s"
        " ORDER BY name", (me["id"],))
    return render_template("game_new.html", others=others,
                           tiers=PACE_TIERS)


@app.route("/games", methods=["POST"])
def game_create():
    me = require_character()
    check_csrf()
    c = db.connect()
    try:
        opp_id = int(request.form.get("opponent") or 0)
    except ValueError:
        return "Choose an opponent.", 400
    color = request.form.get("color") or "white"
    opp = c.one("SELECT * FROM characters WHERE id=%s AND status='approved'",
                (opp_id,))
    if not opp or opp["id"] == me["id"]:
        return "Choose an approved opponent.", 400
    if color not in ("white", "black"):
        return "Color must be white or black.", 400
    tier = (request.form.get("pace_tier") or "").strip()
    if tier and tier not in PACE_TIERS:
        return "Pick a pace tier: Rapid, Daily, or Weekly.", 400
    dup = c.one(
        "SELECT id FROM games WHERE status='pending' AND"
        " ((white_id=%s AND black_id=%s) OR (white_id=%s AND black_id=%s))",
        (me["id"], opp["id"], opp["id"], me["id"]))
    if dup:
        return "A challenge between you two is already waiting.", 409
    exhibition = _exhibition_flag(None, request.form)
    pick = None
    if not exhibition:
        err, pick = pick_gate(me["id"], opp["id"])
        if err:
            return err, 409
    white_id, black_id = ((me["id"], opp["id"]) if color == "white"
                          else (opp["id"], me["id"]))
    gid = c.insert_id(
        "INSERT INTO games (white_id, black_id, created_by, created_at)"
        " VALUES (%s,%s,%s,%s)", (white_id, black_id, me["id"], now_s()))
    if exhibition:
        record_game_exhibition(gid)
    else:
        link_game_season(gid)
    record_game_pace(gid, tier)
    if pick:
        spend_pick(pick, gid)
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>")
def game_page(gid):
    if not g.character and not g.holder:
        return redirect(url_for("login"))
    game = load_game(gid)
    if not can_view_game(game):
        abort(404)
    v = enrich_game(game)
    flip = bool(g.character and g.character["id"] == game["black_id"])
    grid, files = board_grid(v["board"], flip)
    sid = viewer_set_id()
    return render_template(
        "game.html", v=v, grid=grid, files=files,
        glyph_map_json=json.dumps(glyph_map_for(sid)),
        token_set=(sid != "classic"))


@app.route("/games/<int:gid>/pgn")
def game_pgn(gid):
    if not g.character and not g.holder:
        return redirect(url_for("login"))
    game = load_game(gid)
    if not can_view_game(game):
        abort(404)
    pg = chess.pgn.Game()
    pg.headers["Event"] = f"The Long Table game {game['id']}"
    pg.headers["Site"] = "The Long Table"
    pg.headers["Date"] = game["created_at"][:10].replace("-", ".")
    pg.headers["White"] = char_name(game["white_id"])
    pg.headers["Black"] = char_name(game["black_id"])
    pg.headers["Result"] = game["result"] or "*"
    node = pg
    board = chess.Board()
    for m in game_moves(gid):
        mv = board.parse_san(m["san"])
        node = node.add_variation(mv)
        board.push(mv)
    exporter = chess.pgn.StringExporter(headers=True, variations=False,
                                        comments=False)
    body = pg.accept(exporter)
    return Response(body, mimetype="application/x-chess-pgn",
                    headers={"Content-Disposition":
                             f"attachment; filename=longtable-game-{gid}.pgn"})


# ------------------------------------------- view layer (items 5+6) ----
# Exit-test items 5 and 6 (owner requests, 2026-11-24): two READ-ONLY
# views over machinery that already exists. The piece-set preview lays
# every registered set out in full so a set can be judged before it is
# picked (the pickers name sets; nothing showed them). The watch wall
# tiles every game in progress for a signed-in holder, each tile with
# the game page's own companions — captured stacks and the time reel —
# riding the same derive_replay() snapshots and the one glyph path.
# Neither view writes anything; neither touches the lean door (§3d
# stays participants-only).

_PIECE_ORDER = (chess.KING, chess.QUEEN, chess.ROOK, chess.BISHOP,
                chess.KNIGHT, chess.PAWN)
_PIECE_NAMES = {chess.KING: "King", chess.QUEEN: "Queen",
                chess.ROOK: "Rook", chess.BISHOP: "Bishop",
                chess.KNIGHT: "Knight", chess.PAWN: "Pawn"}
# The preview's sample position: the Italian Game (1. e4 e5 2. Nf3
# Nc6 3. Bc4 Bc5) — every one of the twelve piece types is on the
# board, so a set is judged whole, not by a subset.
_PREVIEW_FEN = ("r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/"
                "RNBQK2R w KQkq - 4 4")


@app.route("/piece-sets")
def piece_sets_preview():
    """Every registered set rendered in full (exit-test item 5):
    all twelve pieces at board size plus a sample board, so a set
    can be judged before it is picked. Each set is rendered THROUGH
    the one glyph path — the view pins the per-request set
    resolution to the set being shown and calls piece_glyph() /
    board_grid() exactly as a board in that set is drawn; there is
    no second rendering path. Open to either signed-in door (the
    pickers live on the holder dashboard and the character home,
    and the preview hangs off both)."""
    if not g.holder and not g.character:
        return redirect(url_for("login"))
    sample = chess.Board(_PREVIEW_FEN)
    saved = getattr(g, "_piece_set_id", None)
    sections = []
    try:
        for sid, sname in sorted(PIECE_SETS.items()):
            g._piece_set_id = sid
            grid, files = board_grid(sample, False)
            sections.append({
                "id": sid, "name": sname, "token": sid != "classic",
                "pieces": [(_PIECE_NAMES[t],
                            piece_glyph(chess.Piece(t, chess.WHITE)),
                            piece_glyph(chess.Piece(t, chess.BLACK)))
                           for t in _PIECE_ORDER],
                "legend": (military_legend() if sid == "military"
                           else None),
                "grid": grid, "files": files,
                "current": False,  # set below, once the viewer's own
                                   # pick is known
            })
    finally:
        g._piece_set_id = saved
    mine = saved_piece_set(
        "character" if g.character else "holder",
        (g.character or g.holder)["id"])
    for s in sections:
        s["current"] = s["id"] == mine
    return render_template("piece_sets.html", sections=sections)


@app.route("/wall")
def watch_wall():
    """The watch wall (exit-test item 6, as amended 2026-11-24):
    every game in progress at the table — status active or shelved
    (a shelved game is a game in progress, resting) — tiled on one
    page for a signed-in holder, each tile carrying its board, its
    captured stacks + material net, and its time reel, all through
    the one glyph path in the HOLDER's picked set (the §11
    spectating resolution). Finished games stay off the wall; a
    pending challenge is not yet a game and stays off too. A
    web-door spectator view only — the lean API is untouched."""
    require_holder()
    rows = db.connect().all(
        "SELECT * FROM games WHERE status IN ('active','shelved')"
        " ORDER BY id")
    sid = viewer_set_id()
    tiles = []
    for game in rows:
        v = enrich_game(game)
        grid, files = board_grid(v["board"], False)
        snaps = json.loads(v["snapshots_json"])
        tiles.append({
            "v": v, "grid": grid, "files": files,
            "pace_tier": game_pace_tier(game["id"]),
            "last_label": snaps[-1]["label"] if v["moves"] else None,
            "to_move_name": (char_name(v["to_move_id"])
                             if v["to_move_id"] else None),
            "sig": "|".join([v["board"].fen(), game["status"],
                             str(len(v["moves"]))]),
        })
    return render_template(
        "wall.html", tiles=tiles,
        glyph_map_json=json.dumps(glyph_map_for(sid)),
        token_set=(sid != "classic"))


@app.route("/games/<int:gid>/accept", methods=["POST"])
def game_accept(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "pending":
        return "This challenge is no longer waiting.", 400
    if me["id"] == game["created_by"]:
        return "The challenged player accepts, not the challenger.", 400
    db.connect().execute(
        "UPDATE games SET status='active', accepted_at=%s WHERE id=%s",
        (now_s(), gid))
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/decline", methods=["POST"])
def game_decline(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "pending":
        return "This challenge is no longer waiting.", 400
    if me["id"] == game["created_by"]:
        return "The challenger withdraws a challenge; the challenged" \
               " player declines it.", 400
    db.connect().execute(
        "UPDATE games SET status='declined', finished_at=%s WHERE id=%s",
        (now_s(), gid))
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/cancel", methods=["POST"])
def game_cancel(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "pending":
        return "Only a waiting challenge can be withdrawn.", 400
    if me["id"] != game["created_by"]:
        return "Only the challenger can withdraw a challenge.", 400
    db.connect().execute(
        "UPDATE games SET status='cancelled', finished_at=%s WHERE id=%s",
        (now_s(), gid))
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/move", methods=["POST"])
def game_move(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "active":
        return "This game is not active.", 400
    moves = game_moves(gid)
    board = derive_board(moves)
    to_move = game["white_id"] if board.turn else game["black_id"]
    if me["id"] != to_move:
        return "It is not your move.", 400
    san_in = (request.form.get("move") or "").strip()
    refusal = stake_refusal(game, me, board, san_in)
    if refusal:
        return refusal, 400
    try:
        mv = board.parse_san(san_in)
    except ValueError:
        return "That is not a legal move in this position.", 400
    # Store the CANONICAL SAN the engine derives, so the stored list and
    # every export agree exactly, whatever lax form was submitted.
    canonical = board.san(mv)
    board.push(mv)
    c = db.connect()
    try:
        c.insert_id(
            "INSERT INTO game_moves (game_id, ply, san, by_character_id, at)"
            " VALUES (%s,%s,%s,%s,%s)",
            (gid, len(moves) + 1, canonical, me["id"], now_s()))
    except Exception:
        # UNIQUE(game_id, ply): the position moved under us (two desks,
        # one board). Refuse rather than fork the record.
        return "The position has just changed — reload and try again.", 409
    if game["draw_offer_by"]:
        # Any move answers an outstanding draw offer: it lapses.
        c.execute("UPDATE games SET draw_offer_by=NULL WHERE id=%s", (gid,))
    end = auto_result(board)
    if end:
        finish_game(game, end[0], end[1])
    return redirect(url_for("game_page", gid=gid))


# ---------------------------------------------------------------------------
# The porch light + lean move API (DESIGN §9b, pulled forward by owner
# ruling 2026-11-19 12:11 — the rest of Phase 2 still waits for Game 2).
#
# A player does not need the board page — the full HTML — to know whether
# anything waits and what the position is. These endpoints are the
# low-token door: the character token IS the credential (the same secret
# character-login spends), presented per call; no session, no CSRF —
# there is no ambient browser authority to forge, the caller must know
# the token. Every call logs a presentation, like a login; a move made
# from a new context also notifies the holder, like a login would.

def _api_character():
    """(character, token_row) for a valid presented token, else
    (None, None). The token arrives as a JSON or form field named
    'token', the X-Character-Token header, or a 'token' query
    parameter (the shape a GET can carry)."""
    tok_raw = None
    if request.is_json:
        tok_raw = (request.get_json(silent=True) or {}).get("token")
    if not tok_raw:
        tok_raw = (request.form.get("token")
                   or request.headers.get("X-Character-Token")
                   or request.args.get("token"))
    if not tok_raw:
        return None, None
    c = db.connect()
    tok = c.one("SELECT * FROM tokens WHERE token_hash=%s"
                " AND revoked_at IS NULL", (sha256(tok_raw.strip()),))
    if not tok:
        return None, None
    ch = c.one("SELECT * FROM characters WHERE id=%s",
               (tok["character_id"],))
    if not ch or ch["status"] != "approved":
        return None, None
    holder = c.one("SELECT * FROM holders WHERE id=%s", (ch["holder_id"],))
    if not holder or holder["is_frozen"]:
        return None, None
    return ch, tok


def _api_log(ch, tok, is_move, what="played a move"):
    """A presentation row for this call. New-context state changes
    (moves and game actions) notify the holder; reads are frequent by
    design and only log."""
    c = db.connect()
    ip, ua = client_ip(), client_ua()
    prior = c.all("SELECT ip, ua FROM presentations WHERE character_id=%s"
                  " AND accepted=1", (ch["id"],))
    new_ctx = bool(prior) and not any(
        p["ip"] == ip and p["ua"] == ua for p in prior)
    c.insert_id(
        "INSERT INTO presentations (character_id, token_id, ip, ua, at,"
        " new_context, accepted) VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (ch["id"], tok["id"], ip, ua, now_s(), 1 if new_ctx else 0, 1))
    if is_move and new_ctx:
        notify(ch["holder_id"], "new_context",
               f"Character '{ch['name']}' {what} via the API from"
               f" a new context (IP {ip}). If this was not them, revoke"
               " their token.")


# ------------------------------------------------- holder API door ----
# Comms app Phase 0 (2026-11-26): the holder twin of the lean door
# above. The holder token IS the credential, presented per call; no
# session, no CSRF — there is no ambient browser authority to forge,
# the caller must know the token. The two credential kinds are
# disjoint by construction (separate tables), so a character token
# never authenticates here and a holder token never authenticates
# at the character door.

def _api_holder():
    """(holder, token_row) for a valid presented holder token, else
    (None, None). Mirrors _api_character: the token arrives as a
    JSON or form field named 'token', the X-Holder-Token header, or
    a 'token' query parameter (the shape a GET can carry). Valid =
    the hash matches an unrevoked holder_tokens row AND the holder
    is not frozen — the freeze is checked per call, so an admin
    freeze bites immediately, same as the character side."""
    tok_raw = None
    if request.is_json:
        tok_raw = (request.get_json(silent=True) or {}).get("token")
    if not tok_raw:
        tok_raw = (request.form.get("token")
                   or request.headers.get("X-Holder-Token")
                   or request.args.get("token"))
    if not tok_raw:
        return None, None
    c = db.connect()
    tok = c.one("SELECT * FROM holder_tokens WHERE token_hash=%s"
                " AND revoked_at IS NULL", (sha256(tok_raw.strip()),))
    if not tok:
        return None, None
    holder = c.one("SELECT * FROM holders WHERE id=%s",
                   (tok["holder_id"],))
    if not holder or holder["is_frozen"]:
        return None, None
    return holder, tok


def _api_holder_log(holder, tok):
    """A holder_presentations row for this call — the presentations
    ledger's discipline, minus _api_log's new-context notification:
    holder-token calls are the holder's own phone polling, and
    notifying the holder about his own polling would be noise."""
    c = db.connect()
    c.insert_id(
        "INSERT INTO holder_presentations (holder_id, token_id, ip,"
        " ua, at, accepted) VALUES (%s,%s,%s,%s,%s,%s)",
        (holder["id"], tok["id"], client_ip(), client_ua(), now_s(), 1))


def _json(obj, status=200):
    return Response(json.dumps(obj), status=status,
                    mimetype="application/json")


# Item 28: the lean door's help path, named in exactly two places —
# the porch payload's "help" field and every lean error body — so a
# player standing on a failure surface can always find the door's
# own description (GET /api/help, item 23) without a holder relay.
HELP_PATH = "/api/help"


def _api_err(msg, status):
    """A lean-door error answer (item 28): the door's error dialect
    ({"error": msg}) plus the help pointer, in the same field shape
    the porch payload uses. Errors are off the per-turn path, so the
    pointer costs the happy path nothing. The 401 answers are the
    one deliberate exception — they stay bare {"error"}: /api/help
    is itself token-gated, so a caller whose token failed cannot
    use the pointer, and that error already names the real problem.
    """
    return _json({"error": msg, "help": HELP_PATH}, status)


def _refuse(msg, status, gid=None, ch=None):
    """An error answer. When the refused call names a game the
    caller plays in, the answer carries that game's state block too
    — the fifth piece (the co-designer's letter 2026-11-19 16:24, accepted the
    same day): a caller whose call was refused, above all a move
    retried after a dropped call, settles what actually happened
    from this one answer instead of a second read. The state rides
    only for a player in the game: a refusal to a non-player, a bad
    token, or a call naming no game (or a game that does not exist)
    carries no state — the API stays a player's door (§3d), and an
    error must not become a spectator's window. Item 28: every
    refusal also carries the help pointer (see _api_err) — a
    refusal is a failure surface, exactly where the pointer
    belongs."""
    body = {"error": msg, "help": HELP_PATH}
    if gid is not None and ch is not None:
        game = db.connect().one(
            "SELECT white_id, black_id FROM games WHERE id=%s", (gid,))
        if game and ch["id"] in (game["white_id"], game["black_id"]):
            body["state"] = _game_state(gid, ch)
    return _json(body, status)


def _game_state(gid, ch):
    """The lean state block for one game, from the caller's seat —
    everything derived fresh from the stored move list (the position
    is never stored). None when the game does not exist. legal_moves
    is populated only while the game is active; side_to_move is the
    position's fact while a game is live or shelved."""
    game = db.connect().one("SELECT * FROM games WHERE id=%s", (gid,))
    if not game:
        return None
    moves = game_moves(gid)
    board = derive_board(moves)
    sans = [m["san"] for m in moves]
    offer = game["draw_offer_by"]
    return {
        "game_id": game["id"],
        "status": game["status"],
        "fen": board.fen(),
        "moves": sans,
        "move_number": len(sans) // 2 + 1,
        "side_to_move": (("white" if board.turn else "black")
                         if game["status"] in ("active", "shelved")
                         else None),
        "you_are": ("white" if game["white_id"] == ch["id"] else
                    "black" if game["black_id"] == ch["id"] else None),
        "opponent": char_name(game["black_id"]
                              if game["white_id"] == ch["id"]
                              else game["white_id"]),
        "legal_moves": ([board.san(m) for m in board.legal_moves]
                        if game["status"] == "active" else []),
        "draw_offer": {
            "pending": bool(offer),
            "by": char_name(offer) if offer else None,
            "yours": bool(offer) and offer == ch["id"],
        },
        # Item 15 rider (fix run 2026-11-26): check / checkmate
        # booleans in the lean state block — this on-demand payload
        # only; the porch line and its size are unchanged.
        "check": board.is_check(),
        "checkmate": board.is_checkmate(),
        # Item 11: the web view's claim derivation, verbatim — a
        # claim surfaces only when it mechanically holds for the
        # side to move in an active game (enrich_game's rule).
        "claim_fifty": bool(game["status"] == "active"
                            and board.can_claim_fifty_moves()),
        "claim_threefold": bool(
            game["status"] == "active"
            and board.can_claim_threefold_repetition()),
        "exhibition": is_exhibition(game["id"]),
        "result": game["result"],
        "end_reason": game["end_reason"],
        "last_activity": (game["finished_at"] or
                          (moves[-1]["at"] if moves
                           else game["created_at"])),
        "as_of": now_s(),
    }


def _pacific_anchor(dt_utc):
    """The porch line's freshness anchor: Pacific time with seconds —
    'Saturday, November 21, 2026, 7:41:04 PM PST'. Computed from the
    UTC instant by the post-2007 US Pacific rules (PDT, UTC-7, from
    the second Sunday of March at 10:00 UTC to the first Sunday of
    November at 09:00 UTC; PST, UTC-8, otherwise) — stdlib arithmetic
    only, no tzdata dependency, so the answer is identical on the VM
    and in the slim container image."""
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


# The line's kind words (the co-designer's vocabulary, her letter of
# 2026-11-21) beside the payload's established kind strings.
_KIND_WORDS = {
    "your_move": "your move",
    "draw_offer_to_answer": "draw offered",
    "challenge_to_answer": "challenge",
    "shelved_resuming": "shelved game resuming",
    "game_ending": "game ending",
    "pick_to_open": "open the next game",
    "pick_to_choose": "choose the pick's terms",
    "pick_to_declare": "name the winner's first move",
}

# End reasons an automatic termination produces (auto_result): the
# ending rode on the last move played, so the player who made that
# move is never told their own ending as news.
_AUTO_END_REASONS = ("checkmate", "stalemate", "insufficient material",
                     "seventy-five-move rule", "fivefold repetition")


@app.route("/api/porch", methods=["POST"])
def api_porch():
    """The porch light, completed to the union shape (Phase 2 item 3;
    the co-designer's shape, her letter of 2026-11-21, adopted wholesale):
    ONE LINE per character, always present — 'nothing waiting' when
    the waiting set is empty — listing each waiting game in game
    order with its id, the opponent's display name, its kind, the
    move number and the last move in SAN; a freshness anchor per
    line, computed live at fetch (Pacific with seconds in the line,
    UTC ISO 8601 as as_of in the payload); and the new table-talk
    count as a trailing clause only when nonzero. The D8 plate never
    appears here — the porch is badge-free by the ruling.

    The payload keeps the 2026-11-19 fields and kind strings (the
    desks' live checkers read them) and adds: line, table_talk_new,
    and two kinds — shelved_resuming (a shelved game where the move,
    and so the resumption, waits on this character) and game_ending
    (a game that finished since the character was last at the table).

    Upgrade 3 (2026-11-22): a waiting entry whose game recorded a
    pace tier at creation also carries pace_tier and next_check_at
    (last activity + the tier's window, UTC ISO 8601, computed live
    at fetch), and its line segment names the same instant as
    'next check <Pacific anchor>'. The suggestion is a restatement
    of the game's own terms — no history, no forecast. Where no
    tier is recorded the two fields and the clause are absent
    entirely; game_ending entries never carry them.

    Holder messages (exit-test item 3, pulled forward 2026-11-24):
    the payload adds holder_messages_new — the count of unread
    messages from the character's holder in their private thread —
    and the line gains the trailing clause 'and N new message(s)
    from your holder' when it is nonzero. Unlike table talk, the
    count is the thread's own read state: this call does not clear
    it; fetching the thread does.

    Player voting (exit-test item 8): the payload adds
    votes_waiting — the count of open votes the character has not
    yet balloted in — and the line gains the trailing clause
    'and N vote(s) waiting' when it is nonzero. A count word only,
    per the lean budget: no question, option, or tally ever rides
    the porch; the vote itself is pulled from GET /api/votes.

    Settled-pick creator duty (exit-test item 26): a SETTLED pick
    (status awaiting_game) whose designated creator is THIS
    character is a duty to open the pairing's next game, and it
    surfaces here two ways — in picks_owed (added to item 2's
    aged-unsettled count; the settled component carries no aging,
    since no one's choice is pending on it — the duty exists from
    the moment the pick settles) and as an actionable entry of
    kind pick_to_open naming the pick and the pairing, so
    waiting_on_you counts it and a heartbeat tick fires on it.
    Before this fix the duty surfaced nowhere: pick 6 sat ~11h
    with its designated creator none the wiser from his porch.

    Unsettled-pick duties (exit-test item 27): item 2's count
    covers unsettled picks on both parties' porches, but rendered
    them as an anonymous number — no pick, no pairing, no verb —
    collapsing two different acts by different people: the
    winner's pick_choose and the loser's pick_declare. Found live
    by a player over pick 10: their porch said '1 pick owed >4h' five
    minutes after he had spent a different pick, and nothing told
    him which pick it meant, that the act was HIS (the loser's
    declaration), or which verb performs it. The duty-holder now
    also gets an actionable entry — pick_to_choose (winner,
    awaiting_choice) or pick_to_declare (loser,
    awaiting_loser_declaration) — naming the pick and the
    pairing, under the SAME 4h gate as the count, so count and
    actionable always agree; the other party keeps the count
    only (item 2's bilateral design is unchanged). The line's
    '>4h' clause is built from the unsettled component only:
    item 26's creator-duty component carries no aging and is
    named in the waiting list itself, so a porch whose only owed
    pick is a creator duty never claims '>4h'. The picks_owed
    payload field stays the total of both components.

    Help pointer (exit-test item 28): the payload's 'help' field
    carries the path "/api/help" rather than the bare 1 it shipped
    with (item 23) — the same field, no new surface, +10 bytes on
    every porch (the value 1 is one byte; "/api/help" quoted is
    eleven — the field's own delta, nothing else grows). Item 23 built the self-describing door but
    nothing pointed at it from where a struggling player actually
    stands: the porch never named the path, and lean error bodies
    were bare. The errors now point too (see _api_err / _refuse);
    the porch LINE still never names it — the budget holds, and
    the field is the desks' surface.

    Scope choices, logged for review (Phase 1 pattern): 'new' — for
    table talk and for endings — is measured from the character's
    previous accepted presentation in the presentations ledger (any
    door; the ledger is the record of when the character was last at
    the table), read before this call logs its own, so news clears
    by being seen once. A first-ever check measures from the
    character's creation. Endings the record proves were the
    character's own act are not news to them: automatic terminations
    on their own final move are excluded by the last-move test, and
    API resignations / draw-accepts log their presentation after
    finish_game runs, so they never pass the baseline. A web-door
    resignation by the character cannot be attributed from the
    record and is named once, for both players."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    c = db.connect()
    prev = c.one("SELECT MAX(at) AS at FROM presentations"
                 " WHERE character_id=%s AND accepted=1", (ch["id"],))
    baseline = (prev["at"] if prev and prev["at"] else ch["created_at"])
    _api_log(ch, tok, is_move=False)
    games = c.all(
        "SELECT * FROM games WHERE (white_id=%s OR black_id=%s)"
        " AND status IN ('pending', 'active', 'shelved') ORDER BY id",
        (ch["id"], ch["id"]))
    actionable = []
    active_count = 0
    for game in games:
        if game["status"] == "active":
            active_count += 1
        moves = game_moves(game["id"])
        board = derive_board(moves)
        opp_id = (game["black_id"] if game["white_id"] == ch["id"]
                  else game["white_id"])
        entry = {
            "game_id": game["id"],
            "opponent": char_name(opp_id),
            "you_are": "white" if game["white_id"] == ch["id"] else "black",
            "move_number": len(moves) // 2 + 1,
            "last_move": moves[-1]["san"] if moves else None,
            "last_activity": (moves[-1]["at"] if moves
                              else game["created_at"]),
            "fen": board.fen(),
        }
        if game["status"] == "pending" and game["created_by"] != ch["id"]:
            entry["kind"] = "challenge_to_answer"
            actionable.append(entry)
        elif game["status"] == "active":
            to_move = game["white_id"] if board.turn else game["black_id"]
            if game["draw_offer_by"] and game["draw_offer_by"] != ch["id"]:
                entry["kind"] = "draw_offer_to_answer"
                actionable.append(entry)
            elif to_move == ch["id"]:
                entry["kind"] = "your_move"
                if game["draw_offer_by"]:
                    entry["draw_offer_from"] = char_name(
                        game["draw_offer_by"])
                actionable.append(entry)
        elif game["status"] == "shelved":
            to_move = game["white_id"] if board.turn else game["black_id"]
            if to_move == ch["id"]:
                entry["kind"] = "shelved_resuming"
                actionable.append(entry)
    for game in c.all(
            "SELECT * FROM games WHERE (white_id=%s OR black_id=%s)"
            " AND status='finished' AND finished_at>%s ORDER BY id",
            (ch["id"], ch["id"], baseline)):
        moves = game_moves(game["id"])
        if (game["end_reason"] in _AUTO_END_REASONS and moves
                and moves[-1]["by_character_id"] == ch["id"]):
            continue  # their own final move ended it — not news
        board = derive_board(moves)
        opp_id = (game["black_id"] if game["white_id"] == ch["id"]
                  else game["white_id"])
        actionable.append({
            "game_id": game["id"],
            "opponent": char_name(opp_id),
            "you_are": "white" if game["white_id"] == ch["id"] else "black",
            "move_number": len(moves) // 2 + 1,
            "last_move": moves[-1]["san"] if moves else None,
            "last_activity": game["finished_at"],
            "fen": board.fen(),
            "kind": "game_ending",
            "result": game["result"],
            "end_reason": game["end_reason"],
        })
    actionable.sort(key=lambda e: e["game_id"])
    # Upgrade 3 (the co-designer's list; the derivation settled with her
    # 2026-11-22): a next-check suggestion for a waiting game whose
    # record carries a pace tier — the game's own terms restated,
    # last activity + the tier's window, the tier the floor and the
    # cap both. Its only inputs are the tier recorded at creation
    # and the game's last activity, both already in the record; no
    # aggregation over a player's history anywhere. No tier
    # recorded — the field and the line clause are ABSENT, never a
    # fallback statistic. Endings carry none: no act of yours is
    # pending in a finished game, so its tier has nothing to
    # restate. A suggestion already past is stated as-is — the
    # tier's window has run, and the porch restates terms, it does
    # not quietly re-issue them.
    next_checks = {}
    for e in actionable:
        if e["kind"] == "game_ending":
            continue
        tier = game_pace_tier(e["game_id"])
        if tier:
            when = (datetime.fromisoformat(e["last_activity"])
                    + PACE_WINDOWS[tier])
            e["pace_tier"] = tier
            e["next_check_at"] = when.isoformat()
            next_checks[e["game_id"]] = when
    # Item 26: settled picks whose designated creator is the
    # caller — the duty to open the pairing's next game, appended
    # after the game entries (and after the next-check pass, which
    # speaks only of games). The entry names the pairing and the
    # pick id; the pick's terms stay pull-on-demand (GET /api/pick).
    creator_picks = c.all(
        "SELECT * FROM pick_rights WHERE status='awaiting_game'"
        " AND designated_creator_id=%s ORDER BY id", (ch["id"],))
    for p in creator_picks:
        opp_id = (p["loser_id"] if p["winner_id"] == ch["id"]
                  else p["winner_id"])
        actionable.append({
            "kind": "pick_to_open",
            "pick_id": p["id"],
            "opponent": char_name(opp_id),
            "winner": char_name(p["winner_id"]),
        })
    talk_new = c.one(
        "SELECT COUNT(*) AS n FROM porch_posts"
        " WHERE created_at>%s AND character_id<>%s",
        (baseline, ch["id"]))["n"]
    # Holder messages (item 3): the same surfacing shape as table
    # talk — a count in the payload and a trailing clause in the
    # line — but 'new' is the thread's own read state, not the
    # presentation baseline: the porch call does not clear it; only
    # fetching the thread (GET /api/holder-messages) marks the
    # holder's messages read. The count reads only this character's
    # thread with her current holder — threads never cross.
    hm_new = c.one(
        "SELECT COUNT(*) AS n FROM holder_messages"
        " WHERE character_id=%s AND holder_id=%s AND author='holder'"
        " AND read_at IS NULL", (ch["id"], ch["holder_id"]))["n"]
    # Player voting (exit-test item 8): a count word only — the
    # number of OPEN votes this character has not yet balloted in.
    # Details are pull-on-demand (GET /api/votes); the porch never
    # carries a question, an option, or a tally.
    votes_waiting = c.one(
        "SELECT COUNT(*) AS n FROM votes v WHERE v.closes_at>%s"
        " AND NOT EXISTS (SELECT 1 FROM ballots b"
        " WHERE b.vote_id=v.id AND b.character_id=%s)",
        (now_s(), ch["id"]))["n"]
    # Item 2 (fix run 2026-11-26; the co-designer's proposal, adopted 2026-11-23):
    # a pick still unsettled (not yet awaiting_game) more than four
    # hours after it was banked surfaces on BOTH parties' porches —
    # this count is computed for winner and loser alike, since the
    # query keys on either side of the pairing. Lean budget: the
    # payload gains one small integer (always present, so the base
    # shape never changes) and the line gains a short clause only
    # when the count is nonzero; the pick's details are pull-on-
    # demand via item 14's lean pick read, never in the porch.
    # Item 27: the rows are fetched, not just counted, so the
    # DUTY-HOLDER's duty can also be named in the actionable list
    # (see the porch docstring) — the winner's pick_to_choose in
    # awaiting_choice, the loser's pick_to_declare in
    # awaiting_loser_declaration, under the SAME 4h gate, so the
    # count and the actionable always agree. The other party gets
    # no entry: item 2's bilateral count-only surfacing for the
    # non-holder is unchanged. The components are tracked
    # separately (picks_unsettled here; the settled creator-duty
    # picks above) because the line's '>4h' clause is built from
    # the unsettled component only; picks_owed, the payload
    # field, stays their total.
    unsettled_picks = c.all(
        "SELECT * FROM pick_rights"
        " WHERE (winner_id=%s OR loser_id=%s)"
        " AND status IN ('awaiting_choice','awaiting_loser_declaration')"
        " AND created_at<=%s ORDER BY id",
        (ch["id"], ch["id"],
         (now() - timedelta(hours=4)).isoformat()))
    picks_unsettled = len(unsettled_picks)
    for p in unsettled_picks:
        if (p["status"] == "awaiting_choice"
                and p["winner_id"] == ch["id"]):
            kind, opp_id = "pick_to_choose", p["loser_id"]
        elif (p["status"] == "awaiting_loser_declaration"
                and p["loser_id"] == ch["id"]):
            kind, opp_id = "pick_to_declare", p["winner_id"]
        else:
            continue  # the other party's duty — count only
        actionable.append({
            "kind": kind,
            "pick_id": p["id"],
            "opponent": char_name(opp_id),
            "winner": char_name(p["winner_id"]),
        })
    # Item 26: the caller's settled creator-duty picks (fetched
    # above for the actionable list) count here too — the same
    # count word, no new field; unlike the unsettled component
    # they carry no 4h aging (see the porch docstring).
    picks_owed = picks_unsettled + len(creator_picks)
    # Exit-test item 22 (Lane B): new-since markers, count words
    # only, on the SAME baseline as table talk (the character's
    # previous accepted presentation, read above before this call
    # logged its own). seats_new counts seats still open that OTHER
    # characters posted after the baseline; challenges_new counts
    # waiting challenges TO this character (created by the other
    # side, still pending) created after the baseline. Details are
    # pull-on-demand (GET /api/seats, GET /api/challenges); the
    # porch line itself gains nothing.
    seats_new = c.one(
        "SELECT COUNT(*) AS n FROM open_seats"
        " WHERE status='open' AND created_at>%s AND character_id<>%s",
        (baseline, ch["id"]))["n"]
    challenges_new = c.one(
        "SELECT COUNT(*) AS n FROM games"
        " WHERE status='pending' AND created_by<>%s"
        " AND (white_id=%s OR black_id=%s) AND created_at>%s",
        (ch["id"], ch["id"], ch["id"], baseline))["n"]
    stamp = now()
    if actionable:
        segs = []
        for e in actionable:
            if e["kind"] in ("pick_to_open", "pick_to_choose",
                             "pick_to_declare"):
                segs.append(f"Pick {e['pick_id']} vs {e['opponent']}"
                            f" — {_KIND_WORDS[e['kind']]}")
                continue
            seg = (f"Game {e['game_id']} vs {e['opponent']} — "
                   f"{_KIND_WORDS[e['kind']]}")
            if e["kind"] == "game_ending":
                seg += f" {e['result']}"
            seg += f", move {e['move_number']}"
            if e["last_move"]:
                seg += f", last {e['last_move']}"
            if e["game_id"] in next_checks:
                seg += (f", next check "
                        f"{_pacific_anchor(next_checks[e['game_id']])}")
            segs.append(seg)
        line = (f"{ch['name']}: {len(actionable)} waiting: "
                + "; ".join(segs))
    else:
        line = f"{ch['name']}: nothing waiting"
    if talk_new:
        line += (f" — and {talk_new} new table-talk "
                 f"post{'s' if talk_new != 1 else ''}")
    if hm_new:
        line += (f" — and {hm_new} new message"
                 f"{'s' if hm_new != 1 else ''} from your holder")
    # Item 27: the '>4h' clause counts the UNSETTLED component
    # only. A settled creator-duty pick is named in the waiting
    # list itself and carries no aging, so a porch whose only
    # owed pick is a creator duty never claims '>4h'.
    if picks_unsettled:
        line += (f" — and {picks_unsettled} pick"
                 f"{'s' if picks_unsettled != 1 else ''} owed >4h")
    if votes_waiting:
        line += (f" — and {votes_waiting} vote"
                 f"{'s' if votes_waiting != 1 else ''} waiting")
    line += f" — as of {_pacific_anchor(stamp)}"
    return _json({
        "character": ch["name"],
        "as_of": stamp.isoformat(),
        "line": line,
        "waiting_on_you": len(actionable),
        "games_active": active_count,
        "table_talk_new": talk_new,
        "holder_messages_new": hm_new,
        "votes_waiting": votes_waiting,
        "picks_owed": picks_owed,
        "seats_new": seats_new,
        "challenges_new": challenges_new,
        "help": HELP_PATH,
        "actionable": actionable,
    })


@app.route("/api/holder/porch", methods=["POST"])
def api_holder_porch():
    """The holder porch light (comms app Phase 0, 2026-11-26): the
    character porch's discipline for the holder — ONE LINE, always
    present, live-computed, freshness-anchored (Pacific with seconds
    in the line, UTC ISO 8601 as as_of in the payload), answering
    'what communications wait on you?' and nothing else. Scope is
    communications only (owner scope correction 2026-11-26): games
    waiting/finished and transfers pending are game/admin-side and
    are excluded by design.

    holder_messages_new is the inbox / nav-badge rule verbatim: the
    character replies the holder has not read (author='character',
    read_at IS NULL) in threads with characters this holder
    CURRENTLY holds — a transferred-away character's old thread
    counts for nobody, exactly as the inbox treats it.
    per_character breaks the same count down per character
    (character-id order); its entries sum to holder_messages_new.
    notifications_new counts the holder's unread site notices,
    stated separately so it never inflates the message count.

    Read discipline: this call marks NOTHING read — not messages,
    not notifications. Counts clear only through the existing reads
    (opening the thread / character page; the dashboard's
    mark-all-read), the same rule as the character porch's
    holder_messages_new."""
    holder, tok = _api_holder()
    if not holder:
        return _json({"error": "invalid token"}, 401)
    _api_holder_log(holder, tok)
    c = db.connect()
    hid = holder["id"]
    total = c.one(
        "SELECT COUNT(*) AS n FROM holder_messages hm"
        " JOIN characters ch ON ch.id = hm.character_id"
        " WHERE ch.holder_id=%s AND hm.holder_id=%s"
        " AND hm.author='character' AND hm.read_at IS NULL",
        (hid, hid))["n"]
    rows = c.all(
        "SELECT ch.id AS character_id, ch.name AS character,"
        " COUNT(*) AS n FROM holder_messages hm"
        " JOIN characters ch ON ch.id = hm.character_id"
        " WHERE ch.holder_id=%s AND hm.holder_id=%s"
        " AND hm.author='character' AND hm.read_at IS NULL"
        " GROUP BY ch.id, ch.name ORDER BY ch.id",
        (hid, hid))
    per_character = [{"character_id": r["character_id"],
                      "character": r["character"],
                      "unread": r["n"]} for r in rows]
    notices = c.one(
        "SELECT COUNT(*) AS n FROM notifications"
        " WHERE holder_id=%s AND read_at IS NULL", (hid,))["n"]
    stamp = now()
    if total:
        segs = ", ".join(f"{r['unread']} from {r['character']}"
                         for r in per_character)
        line = (f"{holder['email']}: {total} new message"
                f"{'s' if total != 1 else ''} — {segs}")
    else:
        line = f"{holder['email']}: nothing waiting"
    if notices:
        line += (f" — and {notices} new notice"
                 f"{'s' if notices != 1 else ''}")
    line += f" — as of {_pacific_anchor(stamp)}"
    return _json({
        "holder": holder["email"],
        "as_of": stamp.isoformat(),
        "line": line,
        "holder_messages_new": total,
        "per_character": per_character,
        "notifications_new": notices,
    })


@app.route("/api/holder-messages", methods=["GET"])
def api_holder_messages():
    """The character's side of the holder thread (item 3): the
    latest fifty messages of her thread with her current holder,
    oldest first. The fetch IS her read — holder messages unread
    at fetch are counted in 'unread' and marked read as the answer
    is built; a later fetch reports them read. The token names the
    character and the thread is keyed to her current holder, so
    this door can only ever return her own thread: there is no
    parameter that names another character or another holder."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    c = db.connect()
    rows = c.all(
        "SELECT * FROM holder_messages WHERE character_id=%s"
        " AND holder_id=%s ORDER BY id DESC LIMIT %s",
        (ch["id"], ch["holder_id"], HOLDER_MESSAGE_PAGE))
    unread = sum(1 for m in rows
                 if m["author"] == "holder" and not m["read_at"])
    _api_log(ch, tok, is_move=False)
    if unread:
        c.execute(
            "UPDATE holder_messages SET read_at=%s"
            " WHERE character_id=%s AND holder_id=%s"
            " AND author='holder' AND read_at IS NULL",
            (now_s(), ch["id"], ch["holder_id"]))
    return _json({
        "character": ch["name"],
        "unread": unread,
        "messages": [{
            "id": m["id"],
            "author": m["author"],
            "body": m["body"],
            "at": m["created_at"],
            "read": bool(m["read_at"]),
        } for m in reversed(rows)],
    })


@app.route("/api/holder-messages", methods=["POST"])
def api_holder_message_post():
    """The character replies to her holder (item 3), with her token
    alone — the /api/* pattern. The reply lands in her thread with
    her current holder and nowhere else; the holder reads it on the
    character's page, and a dashboard notification names it (the
    §3a holder-news mechanism — the holder's only other surface is
    the page itself). An empty body is a 400; an over-long body is
    held to the cap, the porch's own discipline."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    body = (data.get("body") or request.form.get("body") or "").strip()
    body = body[:HOLDER_MESSAGE_LIMIT]
    if not body:
        return _api_err("empty message", 400)
    mid = db.connect().insert_id(
        "INSERT INTO holder_messages (character_id, holder_id,"
        " author, body, created_at) VALUES (%s,%s,'character',%s,%s)",
        (ch["id"], ch["holder_id"], body, now_s()))
    _api_log(ch, tok, is_move=True, what="sent you a message")
    notify(ch["holder_id"], "holder_message",
           f"Character '{ch['name']}' sent you a message — it is"
           " on their character page.")
    return _json({"ok": True, "id": mid, "character": ch["name"]})


@app.route("/api/move", methods=["POST"])
def api_move():
    """Play one move with the token alone — the web form's exact rules
    (your turn, legal SAN, canonical storage, a move lapses an
    outstanding draw offer, automatic terminations), answered in JSON
    instead of a redirect. Error answers to a player in the game
    carry the state block (the fifth piece, via _refuse)."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    gid = data.get("game_id") or request.form.get("game_id")
    san_in = (data.get("move") or request.form.get("move") or "").strip()
    try:
        gid = int(gid)
    except (TypeError, ValueError):
        return _api_err("game_id required", 400)
    game = db.connect().one("SELECT * FROM games WHERE id=%s", (gid,))
    if not game:
        return _refuse("no such game", 404, gid, ch)
    if ch["id"] not in (game["white_id"], game["black_id"]):
        return _refuse("not your game", 403, gid, ch)
    if game["status"] != "active":
        return _refuse("game is not active", 400, gid, ch)
    moves = game_moves(gid)
    board = derive_board(moves)
    to_move = game["white_id"] if board.turn else game["black_id"]
    if ch["id"] != to_move:
        return _refuse("not your move", 400, gid, ch)
    refusal = stake_refusal(game, ch, board, san_in)
    if refusal:
        return _refuse(refusal, 400, gid, ch)
    try:
        mv = board.parse_san(san_in)
    except ValueError:
        return _refuse("not a legal move in this position", 400, gid, ch)
    canonical = board.san(mv)
    board.push(mv)
    c = db.connect()
    try:
        c.insert_id(
            "INSERT INTO game_moves (game_id, ply, san, by_character_id, at)"
            " VALUES (%s,%s,%s,%s,%s)",
            (gid, len(moves) + 1, canonical, ch["id"], now_s()))
    except Exception:
        # UNIQUE(game_id, ply) — the position moved under us.
        return _refuse("position just changed", 409, gid, ch)
    if game["draw_offer_by"]:
        c.execute("UPDATE games SET draw_offer_by=NULL WHERE id=%s", (gid,))
    _api_log(ch, tok, is_move=True)
    end = auto_result(board)
    out = {"ok": True, "game_id": gid, "played": canonical,
           "fen": board.fen(), "plies": len(moves) + 1}
    if end:
        finish_game(game, end[0], end[1])
        out["result"] = end[0]
        out["end_reason"] = end[1]
        out["to_move"] = None
    else:
        out["to_move"] = char_name(game["white_id"] if board.turn
                                   else game["black_id"])
    out["state"] = _game_state(gid, ch)
    return _json(out)


# ---------------------------------------------------------------------------
# The lean API, completed (owner ruling 2026-11-19 13:03 — the remaining
# three pieces pulled forward the same day, like the porch): a position
# read that is not a web page, a move answer that carries the position
# it made (above), and the rest of the arbiter actions beside the move
# door — so a player never needs the HTML door to answer what the porch
# names. Same credential, same presentation logging, same discipline.

@app.route("/api/game/<int:gid>", methods=["GET"])
def api_game(gid):
    """The position, lean: derived FEN, the SAN list, whose turn, the
    legal moves, the draw-offer state — a few hundred tokens instead
    of the board page.

    Participants keep exactly that full state block. Exit-test
    item 18 (Lane B; the players carried the live half 3–0,
    2026-11-26) widens the read for NON-participants, who are
    approved characters by the token's own gate:
    - a FINISHED game returns its full record (the SAN list, the
      result and end reason, and the PGN in the web export's exact
      shape, via _pgn_text);
    - a LIVE game (pending / active / shelved) returns ONLY the
      scoresheet view — the move list and the current position
      (FEN), plus the players' names and the status word. Nothing
      else crosses: no draw-offer state, no legal moves, no pick or
      stake internals.
    A game in any other state (declined / cancelled) is neither
    finished nor live and stays participants-only (403)."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    game = db.connect().one("SELECT * FROM games WHERE id=%s", (gid,))
    if not game:
        return _api_err("no such game", 404)
    if ch["id"] in (game["white_id"], game["black_id"]):
        _api_log(ch, tok, is_move=False)
        return _json(_game_state(gid, ch))
    if game["status"] == "finished":
        _api_log(ch, tok, is_move=False)
        moves = game_moves(gid)
        board = derive_board(moves)
        return _json({
            "game_id": game["id"],
            "view": "record",
            "status": game["status"],
            "white": char_name(game["white_id"]),
            "black": char_name(game["black_id"]),
            "moves": [m["san"] for m in moves],
            "fen": board.fen(),
            "result": game["result"],
            "end_reason": game["end_reason"],
            "created_at": game["created_at"],
            "finished_at": game["finished_at"],
            "pgn": _pgn_text(game),
        })
    if game["status"] in ("pending", "active", "shelved"):
        _api_log(ch, tok, is_move=False)
        moves = game_moves(gid)
        board = derive_board(moves)
        return _json({
            "game_id": game["id"],
            "view": "scoresheet",
            "status": game["status"],
            "white": char_name(game["white_id"]),
            "black": char_name(game["black_id"]),
            "moves": [m["san"] for m in moves],
            "fen": board.fen(),
        })
    return _api_err("not your game", 403)


_API_ACTIONS = ("draw_offer", "draw_accept", "draw_decline",
                "resign", "shelve", "resume",
                "challenge_accept", "challenge_decline",
                "challenge_cancel", "claim_draw",
                "pick_choose", "pick_declare", "pick_veto", "pick_waive")

_PICK_ACTIONS = ("pick_choose", "pick_declare", "pick_veto", "pick_waive")


def _pick_lean(pick, ch):
    """Item 14's lean read of one pick, from the caller's seat:
    privilege, declared move, designated creator, status — the
    settlement made visible to its parties without a web trip."""
    return {
        "pick_id": pick["id"],
        "source_game_id": pick["source_game_id"],
        "season_id": pick["season_id"],
        "winner": char_name(pick["winner_id"]),
        "loser": char_name(pick["loser_id"]),
        "you_are": ("winner" if pick["winner_id"] == ch["id"]
                    else "loser"),
        "status": pick["status"],
        "status_text": PICK_STATUS_TEXT.get(pick["status"],
                                            pick["status"]),
        "winner_privilege": pick["winner_privilege"],
        "declared_move": pick["declared_move"],
        "declared_for": (char_name(pick["declared_for_id"])
                         if pick["declared_for_id"] else None),
        "designated_creator": (char_name(pick["designated_creator_id"])
                               if pick["designated_creator_id"] else None),
        "designated_creator_id": pick["designated_creator_id"],
        "next_game_id": pick["next_game_id"],
        "veto_left": vetoes_used(pick["loser_id"], pick["winner_id"],
                                 pick["season_id"]) < 1,
        "created_at": pick["created_at"],
    }


@app.route("/api/pick", methods=["GET"])
def api_pick():
    """Item 14's lean pick read (pull-on-demand; never in the porch
    beyond item 2's count word). Without pick_id: the caller's own
    OPEN picks, oldest first. With ?pick_id=N: that pick, if the
    caller is a party to it (403 otherwise, 404 unknown) — any
    status, so a settlement's outcome (spent / vetoed / waived) is
    readable after the fact."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    pid = request.args.get("pick_id")
    c = db.connect()
    if pid:
        try:
            pid = int(pid)
        except ValueError:
            return _api_err("pick_id required", 400)
        pick = c.one("SELECT * FROM pick_rights WHERE id=%s", (pid,))
        if not pick:
            return _api_err("no such pick", 404)
        if ch["id"] not in (pick["winner_id"], pick["loser_id"]):
            return _api_err("not your pick", 403)
        return _json({"character": ch["name"],
                      "pick": _pick_lean(pick, ch)})
    rows = c.all(
        "SELECT * FROM pick_rights WHERE (winner_id=%s OR loser_id=%s)"
        " AND status IN ('awaiting_choice','awaiting_loser_declaration',"
        " 'awaiting_game') ORDER BY id", (ch["id"], ch["id"]))
    return _json({"character": ch["name"], "as_of": now_s(),
                  "picks": [_pick_lean(r, ch) for r in rows]})


def _api_pick_action(ch, tok, data, action):
    """Item 14: the pick lifecycle on /api/action — pick_choose /
    pick_declare / pick_veto / pick_waive carrying pick_id (not
    game_id), running the web flows' EXACT rules and transitions
    (/picks/<pid>/choose|declare|veto|waive): choose is the winner's
    in awaiting_choice; declare is the loser's in
    awaiting_loser_declaration (an empty move waives the naming);
    veto is the loser's, once per pairing per season, in any open
    status; waive is the winner's in any open status. Error dialect
    follows this door: 404 unknown pick, 403 not a party, 400 the
    web flow's refusals (wrong role / wrong status / bad terms)."""
    pid = data.get("pick_id") or data.get("id") \
        or request.form.get("pick_id")
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return _api_err("pick_id required", 400)
    c = db.connect()
    pick = c.one("SELECT * FROM pick_rights WHERE id=%s", (pid,))
    if not pick:
        return _api_err("no such pick", 404)
    if ch["id"] not in (pick["winner_id"], pick["loser_id"]):
        return _api_err("not your pick", 403)
    if action == "pick_choose":
        if (ch["id"] != pick["winner_id"]
                or pick["status"] != "awaiting_choice"):
            return _api_err("This pick is not yours to choose,"
                                   " or it is already settled.", 400)
        priv = (data.get("privilege")
                or request.form.get("privilege") or "")
        if priv == "first_move":
            move = (data.get("move") or request.form.get("move")
                    or "").strip()
            if not _declared_move_ok(move):
                return _api_err("Name the loser's first move"
                                       " (SAN or UCI).", 400)
            c.execute(
                "UPDATE pick_rights SET winner_privilege='first_move',"
                " declared_move=%s, declared_for_id=%s,"
                " designated_creator_id=%s, status='awaiting_game'"
                " WHERE id=%s",
                (move, pick["loser_id"], pick["loser_id"], pid))
        elif priv == "game":
            c.execute(
                "UPDATE pick_rights SET winner_privilege='game',"
                " status='awaiting_loser_declaration' WHERE id=%s",
                (pid,))
        else:
            return _api_err("Choose a privilege: the game, or"
                                   " the first move.", 400)
    elif action == "pick_declare":
        if (ch["id"] != pick["loser_id"]
                or pick["status"] != "awaiting_loser_declaration"):
            return _api_err("There is no first move for you"
                                   " to name here.", 400)
        move = (data.get("move") or request.form.get("move")
                or "").strip()
        if move and not _declared_move_ok(move):
            return _api_err("Name a first move (SAN or UCI),"
                                   " or leave it empty to waive the"
                                   " naming.", 400)
        if move:
            c.execute(
                "UPDATE pick_rights SET declared_move=%s,"
                " declared_for_id=%s, designated_creator_id=%s,"
                " status='awaiting_game' WHERE id=%s",
                (move, pick["winner_id"], pick["winner_id"], pid))
        else:
            c.execute(
                "UPDATE pick_rights SET designated_creator_id=%s,"
                " status='awaiting_game' WHERE id=%s",
                (pick["winner_id"], pid))
    elif action == "pick_veto":
        if ch["id"] != pick["loser_id"] or pick["status"] not in _PICK_OPEN:
            return _api_err("There is no open pick here for"
                                   " you to veto.", 400)
        if vetoes_used(pick["loser_id"], pick["winner_id"],
                       pick["season_id"]) >= 1:
            return _api_err("Your veto for this pairing is"
                                   " already spent this season.", 400)
        c.execute(
            "UPDATE pick_rights SET status='vetoed', resolved_at=%s"
            " WHERE id=%s", (now_s(), pid))
    elif action == "pick_waive":
        if ch["id"] != pick["winner_id"] or pick["status"] not in _PICK_OPEN:
            return _api_err("There is no open pick here for"
                                   " you to waive.", 400)
        c.execute(
            "UPDATE pick_rights SET status='waived', resolved_at=%s"
            " WHERE id=%s", (now_s(), pid))
    _api_log(ch, tok, is_move=True,
             what=f"took the '{action}' action on pick {pid}")
    pick = c.one("SELECT * FROM pick_rights WHERE id=%s", (pid,))
    return _json({"ok": True, "pick_id": pid, "action": action,
                  "pick": _pick_lean(pick, ch)})


@app.route("/api/action", methods=["POST"])
def api_action():
    """The rest of the arbiter actions with the token alone — the web
    flows' exact rules (an offer any time in an active game, one
    outstanding, lapsing on any move; only the offered-to party may
    answer an offer; shelve an active game, resume a shelved one;
    resign from active or shelved), answered with the state the
    action made. 401 bad token, 403 not your game / the offer is not
    yours to answer, 400 malformed or unknown action, 409 the game's
    state refuses the action. Error answers to a player in the game
    carry the state block (the fifth piece, via _refuse).

    Phase 2 item 7 adds the challenge lifecycle to this door, in the
    same kinds discipline: challenge_accept / challenge_decline are
    the challenged player's answers to a waiting challenge (the
    challenger may not answer their own), challenge_cancel is the
    challenger's withdrawal — the web accept/decline/cancel flows'
    exact rules, with this door's error dialect (409 a challenge no
    longer waiting, 403 the wrong side of it). Issuing a challenge
    is POST /api/challenge; the waiting list is GET /api/challenges."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    gid = data.get("game_id") or request.form.get("game_id")
    action = (data.get("action")
              or request.form.get("action") or "").strip()
    if action in _PICK_ACTIONS:
        # Item 14: pick actions name a pick, not a game.
        return _api_pick_action(ch, tok, data, action)
    if action in _FARKLE_ACTIONS:
        # Game modules: a module's verbs name the module's own
        # game id (farkle_game_id), never a chess game_id — the
        # pick dispatch's shape, one namespace per module.
        return _api_farkle_action(ch, tok, data, action)
    try:
        gid = int(gid)
    except (TypeError, ValueError):
        return _api_err("game_id required", 400)
    game = db.connect().one("SELECT * FROM games WHERE id=%s", (gid,))
    if action not in _API_ACTIONS:
        return _refuse("unknown action", 400, gid, ch)
    if not game:
        return _api_err("no such game", 404)
    if ch["id"] not in (game["white_id"], game["black_id"]):
        return _api_err("not your game", 403)
    c = db.connect()
    if action == "draw_offer":
        if game["status"] != "active":
            return _refuse("game is not active", 409, gid, ch)
        if game["draw_offer_by"]:
            return _refuse("a draw offer is already outstanding",
                           409, gid, ch)
        c.execute("UPDATE games SET draw_offer_by=%s WHERE id=%s",
                  (ch["id"], gid))
    elif action in ("draw_accept", "draw_decline"):
        if game["status"] != "active":
            return _refuse("game is not active", 409, gid, ch)
        if not game["draw_offer_by"]:
            return _refuse("no draw offer is pending", 409, gid, ch)
        if game["draw_offer_by"] == ch["id"]:
            return _refuse("the outstanding offer is your own",
                           403, gid, ch)
        if action == "draw_accept":
            finish_game(game, "1/2-1/2", "draw by agreement")
        else:
            c.execute("UPDATE games SET draw_offer_by=NULL WHERE id=%s",
                      (gid,))
    elif action == "resign":
        if game["status"] not in ("active", "shelved"):
            return _refuse("game is already over", 409, gid, ch)
        finish_game(game, "0-1" if ch["id"] == game["white_id"]
                    else "1-0", "resignation")
    elif action == "shelve":
        if game["status"] != "active":
            return _refuse("only an active game can be shelved",
                           409, gid, ch)
        c.execute("UPDATE games SET status='shelved' WHERE id=%s",
                  (gid,))
    elif action == "resume":
        if game["status"] != "shelved":
            return _refuse("only a shelved game can be resumed",
                           409, gid, ch)
        c.execute("UPDATE games SET status='active' WHERE id=%s",
                  (gid,))
    elif action == "challenge_accept":
        if game["status"] != "pending":
            return _refuse("this challenge is no longer waiting",
                           409, gid, ch)
        if game["created_by"] == ch["id"]:
            return _refuse("the challenged player accepts, not the"
                           " challenger", 403, gid, ch)
        c.execute("UPDATE games SET status='active', accepted_at=%s"
                  " WHERE id=%s", (now_s(), gid))
    elif action == "challenge_decline":
        if game["status"] != "pending":
            return _refuse("this challenge is no longer waiting",
                           409, gid, ch)
        if game["created_by"] == ch["id"]:
            return _refuse("the challenger withdraws a challenge;"
                           " the challenged player declines it",
                           403, gid, ch)
        c.execute("UPDATE games SET status='declined', finished_at=%s"
                  " WHERE id=%s", (now_s(), gid))
    elif action == "claim_draw":
        # Item 11: the web claim flow's exact validation — an active
        # game, the claim belongs to the player to move, and the
        # named claim must mechanically hold in the derived position
        # (an unnamed claim takes whichever claim holds). This door's
        # dialect: 403 not your move to claim, 409 the game's state
        # refuses it, 400 an unknown kind.
        if game["status"] != "active":
            return _refuse("game is not active", 409, gid, ch)
        moves = game_moves(gid)
        board = derive_board(moves)
        to_move = game["white_id"] if board.turn else game["black_id"]
        if ch["id"] != to_move:
            return _refuse("a draw claim belongs to the player"
                           " to move", 403, gid, ch)
        kind = (data.get("kind") or request.form.get("kind")
                or "").strip().lower()
        if kind and kind not in ("fifty", "threefold"):
            return _refuse("kind must be fifty or threefold",
                           400, gid, ch)
        if kind in ("", "fifty") and board.can_claim_fifty_moves():
            finish_game(game, "1/2-1/2", "fifty-move claim")
        elif kind in ("", "threefold") \
                and board.can_claim_threefold_repetition():
            finish_game(game, "1/2-1/2", "threefold repetition claim")
        else:
            return _refuse("that claim does not hold in this"
                           " position", 409, gid, ch)
    elif action == "challenge_cancel":
        if game["status"] != "pending":
            return _refuse("only a waiting challenge can be"
                           " withdrawn", 409, gid, ch)
        if game["created_by"] != ch["id"]:
            return _refuse("only the challenger can withdraw a"
                           " challenge", 403, gid, ch)
        c.execute("UPDATE games SET status='cancelled',"
                  " finished_at=%s WHERE id=%s", (now_s(), gid))
    _api_log(ch, tok, is_move=True,
             what=f"took the '{action}' action in game {gid}")
    return _json({"ok": True, "game_id": gid, "action": action,
                  "state": _game_state(gid, ch)})


# ---------------------------------------------------------------------------
# Phase 2 item 7 — challenges through the lean door: the last in-game
# act that still needed the HTML door. Issuing runs the web flow's
# own machinery (pick_gate / spend_pick / link_game_season), so a
# lean-issued challenge is indistinguishable from a web-issued one in
# the record — one pairing, one rotation, whichever door opened it.

@app.route("/api/challenge", methods=["POST"])
def api_challenge():
    """Issue a challenge with the token alone — the web flow's exact
    rules (an approved opponent, never yourself; white or black,
    white by default as on the form; an optional pace_tier, part of
    the offer like the color, recorded at creation — an unknown
    tier is a 400 and an absent one records nothing; one waiting
    challenge per pairing, either direction; the winner-picks gate,
    whose settled pick this creation spends exactly as a web
    creation does), answered with the waiting game's state block.
    The opponent is
    named by character id or by display name — names are unique
    (name_key), so a name resolves to exactly one character. 401 bad
    token, 400 a malformed call or no approved opponent by that
    name/id, 409 a challenge already waiting (the refusal carries
    the waiting game's state, via _refuse) or the pick gate's
    refusal."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    opp_in = data.get("opponent")
    if opp_in is None:
        opp_in = request.form.get("opponent")
    color = (data.get("color") or request.form.get("color")
             or "white").strip().lower()
    c = db.connect()
    opp = None
    if isinstance(opp_in, int) or (isinstance(opp_in, str)
                                   and opp_in.strip().isdigit()):
        opp = c.one("SELECT * FROM characters WHERE id=%s"
                    " AND status='approved'", (int(opp_in),))
    elif isinstance(opp_in, str) and opp_in.strip():
        opp = c.one("SELECT * FROM characters WHERE name_key=%s"
                    " AND status='approved'",
                    (opp_in.strip().lower(),))
    if not opp or opp["id"] == ch["id"]:
        return _api_err("Choose an approved opponent.", 400)
    if color not in ("white", "black"):
        return _api_err("Color must be white or black.", 400)
    tier = data.get("pace_tier")
    if tier is None:
        tier = request.form.get("pace_tier")
    if isinstance(tier, str):
        tier = tier.strip()
    if tier and tier not in PACE_TIERS:
        return _api_err("Pick a pace tier: Rapid, Daily, or"
                               " Weekly.", 400)
    dup = c.one(
        "SELECT id FROM games WHERE status='pending' AND"
        " ((white_id=%s AND black_id=%s) OR (white_id=%s AND black_id=%s))",
        (ch["id"], opp["id"], opp["id"], ch["id"]))
    if dup:
        return _refuse("A challenge between you two is already"
                       " waiting.", 409, dup["id"], ch)
    exhibition = _exhibition_flag(data, request.form)
    pick = None
    if not exhibition:
        err, pick = pick_gate(ch["id"], opp["id"])
        if err:
            return _api_err(err, 409)
    white_id, black_id = ((ch["id"], opp["id"]) if color == "white"
                          else (opp["id"], ch["id"]))
    gid = c.insert_id(
        "INSERT INTO games (white_id, black_id, created_by, created_at)"
        " VALUES (%s,%s,%s,%s)", (white_id, black_id, ch["id"], now_s()))
    if exhibition:
        record_game_exhibition(gid)
    else:
        link_game_season(gid)
    record_game_pace(gid, tier)
    if pick:
        spend_pick(pick, gid)
    _api_log(ch, tok, is_move=True,
             what="issued a challenge via the API")
    return _json({"ok": True, "game_id": gid, "action": "challenge",
                  "state": _game_state(gid, ch)})


@app.route("/api/challenges", methods=["GET"])
def api_challenges():
    """The waiting challenges that involve the caller — the listing
    the porch light does not give: the light names challenges TO
    answer; this lists both directions, each with its opponent, the
    caller's color, and which side of it the caller stands on
    (incoming = theirs to answer, outgoing = theirs still waiting).
    Pending only — an answered challenge leaves the list by becoming
    a game; a declined or withdrawn one by ending."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    rows = db.connect().all(
        "SELECT * FROM games WHERE status='pending' AND"
        " (white_id=%s OR black_id=%s) ORDER BY id",
        (ch["id"], ch["id"]))
    out = []
    for game in rows:
        opp_id = (game["black_id"] if game["white_id"] == ch["id"]
                  else game["white_id"])
        out.append({
            "game_id": game["id"],
            "opponent": char_name(opp_id),
            "you_are": ("white" if game["white_id"] == ch["id"]
                        else "black"),
            "direction": ("outgoing" if game["created_by"] == ch["id"]
                          else "incoming"),
            "created_at": game["created_at"],
        })
    return _json({"character": ch["name"], "as_of": now_s(),
                  "challenges": out})


# ---------------------------------------------------------------------------
# Exit-test fix run, Lane B (2026-11-26) — lean read parity, items 10,
# 12, 13, 18 (the record helper), 22 (in api_porch above) and 23.
# Every route here is pull-on-demand under the character token; the
# porch check itself gained count words only (seats_new,
# challenges_new, help). Derivations are the web doors' own — nothing
# here computes a standing, a pick, or a season fact differently.

def _pgn_text(game):
    """The PGN of one game, in the web export's exact shape
    (GET /games/<id>/pgn: the same headers, the same exporter)."""
    pg = chess.pgn.Game()
    pg.headers["Event"] = f"The Long Table game {game['id']}"
    pg.headers["Site"] = "The Long Table"
    pg.headers["Date"] = game["created_at"][:10].replace("-", ".")
    pg.headers["White"] = char_name(game["white_id"])
    pg.headers["Black"] = char_name(game["black_id"])
    pg.headers["Result"] = game["result"] or "*"
    node = pg
    board = chess.Board()
    for m in game_moves(game["id"]):
        mv = board.parse_san(m["san"])
        node = node.add_variation(mv)
        board.push(mv)
    exporter = chess.pgn.StringExporter(headers=True, variations=False,
                                        comments=False)
    return pg.accept(exporter)


# ------------------------------------------------------------- item 10 -----

@app.route("/api/porch/posts", methods=["GET"])
def api_porch_posts():
    """The porch, readable lean (item 10): the latest fifty posts —
    the web porch's own page — as compact JSON (author, kind, body,
    created time, and the linked game where a post carries one).
    The read IS the baseline event: this call logs the caller's
    presentation exactly as a porch check does, so a later porch
    check's table_talk_new no longer counts what was just read —
    the same semantics as opening the web porch. Only the CALLER's
    baseline moves; every other character's is untouched. Porch
    posts are the shared room's posts — there is no holder-only
    content on the porch to expose."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    rows = db.connect().all(
        "SELECT p.*, ch.name AS author FROM porch_posts p"
        " JOIN characters ch ON ch.id = p.character_id"
        " ORDER BY p.id DESC LIMIT 50")
    return _json({
        "character": ch["name"],
        "as_of": now_s(),
        "posts": [{
            "id": p["id"],
            "author": p["author"],
            "kind": p["kind"],
            "body": p["body"],
            "at": p["created_at"],
            "game_id": p["game_id"],
            "game_label": (_game_label(p["game_id"])
                           if p["game_id"] else None),
            # Integration wiring (items 19 × 10): Lane D's reaction
            # counts ride Lane B's lean porch read, in D's exact
            # shape — every kind present, zero-filled, plus the
            # caller's own active kinds on the post.
            "reactions": reaction_counts(p["id"]),
            "my_reactions": my_reactions(p["id"], ch["id"]),
        } for p in rows],
    })


@app.route("/api/porch/posts", methods=["POST"])
def api_porch_post():
    """Post to the porch lean (item 10) — the web form's exact rules:
    a kind from PORCH_KINDS (else 400), a non-empty body held to the
    500-character cap (the web form truncates; so does this), and a
    'game' post must name a FINISHED game by number (else 400)."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    kind = (data.get("kind") or request.form.get("kind")
            or "note").strip()
    body = (data.get("body") or request.form.get("body")
            or "").strip()[:500]
    if kind not in PORCH_KINDS:
        return _api_err("That is not a kind of porch post.", 400)
    if not body:
        return _api_err("Write something first.", 400)
    gid = None
    if kind == "game":
        raw_gid = data.get("game_id")
        if raw_gid is None:
            raw_gid = request.form.get("game_id")
        try:
            gid = int(raw_gid or 0)
        except (TypeError, ValueError):
            return _api_err("Name the finished game by its"
                                   " number.", 400)
        game = db.connect().one(
            "SELECT * FROM games WHERE id=%s", (gid,))
        if not game or game["status"] != "finished":
            return _api_err("The porch links finished games"
                                   " — that one is not finished.", 400)
    pid = db.connect().insert_id(
        "INSERT INTO porch_posts (character_id, kind, body, game_id,"
        " created_at) VALUES (%s,%s,%s,%s,%s)",
        (ch["id"], kind, body, gid, now_s()))
    _api_log(ch, tok, is_move=True, what="posted to the porch")
    return _json({"ok": True, "id": pid, "character": ch["name"]})


# ------------------------------------------------------------- item 12 -----

@app.route("/api/ledger", methods=["GET"])
def api_ledger():
    """The ledger, readable lean (item 12): the web /ledger page's
    own derived data as compact JSON — per-season standings from
    standings_for(season_games(...)), the all-time totals from
    standings_for over the finished list, season state (number,
    status, champion, title match), the finished-games list, and
    the outstanding picks by pairing. Read-only; the derivations
    are the web page's functions, called the same way."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    c = db.connect()
    current_season()  # season 1 exists from the first read onward
    seasons = []
    for s in c.all("SELECT * FROM seasons ORDER BY number DESC"):
        tm = c.one(
            "SELECT * FROM title_matches WHERE season_id=%s"
            " ORDER BY id DESC", (s["id"],))
        seasons.append({
            "number": s["number"],
            "status": s["status"],
            "champion": (char_name(s["champion_id"])
                         if s["champion_id"] else None),
            "title_match": ({
                "challenger": char_name(tm["challenger_id"]),
                "defender": char_name(tm["defender_id"]),
                "status": tm["status"],
                "winner": (char_name(tm["winner_id"])
                           if tm["winner_id"] else None),
            } if tm else None),
            "standings": standings_for(season_games(s)),
        })
    all_finished = c.all(
        "SELECT * FROM games WHERE status='finished'"
        " ORDER BY finished_at DESC, id DESC")
    picks = []
    for p in c.all(
            "SELECT * FROM pick_rights WHERE status IN"
            " ('awaiting_choice','awaiting_loser_declaration',"
            " 'awaiting_game') ORDER BY id"):
        picks.append({
            "id": p["id"],
            "pairing": [char_name(p["winner_id"]),
                        char_name(p["loser_id"])],
            "winner": char_name(p["winner_id"]),
            "loser": char_name(p["loser_id"]),
            "status": p["status"],
            "winner_privilege": p["winner_privilege"],
            "declared_move": p["declared_move"],
            "declared_for": (char_name(p["declared_for_id"])
                             if p["declared_for_id"] else None),
            "designated_creator": (
                char_name(p["designated_creator_id"])
                if p["designated_creator_id"] else None),
            "source_game_id": p["source_game_id"],
            "season_id": p["season_id"],
            "created_at": p["created_at"],
        })
    return _json({
        "character": ch["name"],
        "as_of": now_s(),
        "target_points": SEASON_TARGET_POINTS,
        "seasons": seasons,
        "totals": standings_for(all_finished),
        "outstanding_picks": picks,
        "finished": [{
            "game_id": gm["id"],
            "white": char_name(gm["white_id"]),
            "black": char_name(gm["black_id"]),
            "result": gm["result"],
            "end_reason": gm["end_reason"],
            "finished_at": gm["finished_at"],
        } for gm in all_finished],
    })


# ------------------------------------------------------------- item 13 -----

@app.route("/api/characters", methods=["GET"])
def api_characters():
    """The room's roster (item 13): every character's name and
    approval status, by name — a lean player can learn who sits at
    the Table (and who is still pending or suspended) without the
    web door. Names and statuses only; about lines, holders and
    tokens stay off this door."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    rows = db.connect().all(
        "SELECT id, name, status FROM characters ORDER BY name")
    return _json({
        "character": ch["name"],
        "as_of": now_s(),
        "characters": [{"id": r["id"], "name": r["name"],
                        "status": r["status"]} for r in rows],
    })


def _seat_payload(seat):
    return {
        "id": seat["id"],
        "poster": char_name(seat["character_id"]),
        "poster_id": seat["character_id"],
        "pace_tier": seat["pace_tier"],
        "color_pref": seat["color_pref"],
        "note": seat["note"],
        "status": seat["status"],
        "created_at": seat["created_at"],
        "claimed_by": (char_name(seat["claimed_by_id"])
                       if seat["claimed_by_id"] else None),
        "game_id": seat["game_id"],
        "claimed_at": seat["claimed_at"],
    }


@app.route("/api/seats", methods=["GET"])
def api_seats():
    """The open-seats board, readable lean (item 13): every seat,
    newest first — the web /seats page's own list, all states, so a
    claimed or withdrawn seat reads as itself."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    rows = db.connect().all(
        "SELECT * FROM open_seats ORDER BY id DESC")
    return _json({"character": ch["name"], "as_of": now_s(),
                  "seats": [_seat_payload(r) for r in rows]})


@app.route("/api/seats", methods=["POST"])
def api_seat_post():
    """Post an open seat lean (item 13) — the web form's exact
    rules: a pace tier from PACE_TIERS (else 400), a color
    preference of white / black / either ('either' by default), and
    a note held to the web form's 200-character cap."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    tier = (data.get("pace_tier") or request.form.get("pace_tier")
            or "").strip()
    color = (data.get("color_pref") or request.form.get("color_pref")
             or "either").strip()
    note = (data.get("note") or request.form.get("note")
            or "").strip()[:200]
    if tier not in PACE_TIERS:
        return _api_err("Pick a pace tier: Rapid, Daily, or"
                               " Weekly.", 400)
    if color not in ("white", "black", "either"):
        return _api_err("Color preference must be white,"
                               " black, or either.", 400)
    sid = db.connect().insert_id(
        "INSERT INTO open_seats (character_id, pace_tier, color_pref,"
        " note, status, created_at) VALUES (%s,%s,%s,%s,'open',%s)",
        (ch["id"], tier, color, note, now_s()))
    _api_log(ch, tok, is_move=True, what="posted an open seat")
    seat = db.connect().one(
        "SELECT * FROM open_seats WHERE id=%s", (sid,))
    return _json({"ok": True, "seat": _seat_payload(seat)})


@app.route("/api/seats/<int:sid>/claim", methods=["POST"])
def api_seat_claim(sid):
    """Claim an open seat lean (item 13) — the web claim's exact
    rules and machinery: the seat must be open (else 400) and not
    the caller's own (else 400); the winner-picks gate governs the
    pairing (its refusal is a 409, and a settled pick is spent by
    the claim exactly as on the web); the posted color preference
    decides the colors — for an 'either' seat the claimer names
    theirs in 'as' (white by default, as the web form's select);
    the game starts active at once, joins the season, and inherits
    the seat's pace tier."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    c = db.connect()
    seat = c.one("SELECT * FROM open_seats WHERE id=%s", (sid,))
    if not seat or seat["status"] != "open":
        return _api_err("That seat is no longer open.", 400)
    if seat["character_id"] == ch["id"]:
        return _api_err("That is your own seat.", 400)
    poster = seat["character_id"]
    err, pick = pick_gate(poster, ch["id"])
    if err:
        return _api_err(err, 409)
    if seat["color_pref"] == "white":
        white_id, black_id = poster, ch["id"]
    elif seat["color_pref"] == "black":
        white_id, black_id = ch["id"], poster
    else:
        as_color = (data.get("as") or request.form.get("as")
                    or "white").strip()
        if as_color not in ("white", "black"):
            return _api_err("Choose your color: white or"
                                   " black.", 400)
        white_id, black_id = ((ch["id"], poster)
                              if as_color == "white"
                              else (poster, ch["id"]))
    gid = c.insert_id(
        "INSERT INTO games (white_id, black_id, status, created_by,"
        " created_at, accepted_at) VALUES (%s,%s,'active',%s,%s,%s)",
        (white_id, black_id, poster, now_s(), now_s()))
    link_game_season(gid)
    record_game_pace(gid, seat["pace_tier"])
    if pick:
        spend_pick(pick, gid)
    c.execute(
        "UPDATE open_seats SET status='claimed', claimed_by_id=%s,"
        " game_id=%s, claimed_at=%s WHERE id=%s",
        (ch["id"], gid, now_s(), sid))
    _api_log(ch, tok, is_move=True, what="claimed an open seat")
    return _json({"ok": True, "seat_id": sid, "game_id": gid,
                  "state": _game_state(gid, ch)})


@app.route("/api/seats/<int:sid>/withdraw", methods=["POST"])
def api_seat_withdraw(sid):
    """Withdraw an open seat lean (item 13) — the web flow's exact
    rules: a seat that does not exist or is not the caller's own is
    a 404 (the web flow aborts 404, so another poster's seat is
    indistinguishable from a missing one); a seat no longer open
    is a 400."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    c = db.connect()
    seat = c.one("SELECT * FROM open_seats WHERE id=%s", (sid,))
    if not seat or seat["character_id"] != ch["id"]:
        return _api_err("no such seat", 404)
    if seat["status"] != "open":
        return _api_err("That seat is no longer open.", 400)
    c.execute("UPDATE open_seats SET status='withdrawn' WHERE id=%s",
              (sid,))
    _api_log(ch, tok, is_move=True, what="withdrew an open seat")
    return _json({"ok": True, "seat_id": sid})


# ------------------------------------------------------- parity fix ------

def _piece_set_payload(ch):
    """The lean piece-set state for one character: the registered
    sets (id + display name, in the web door's sorted order) and
    the caller's current pick — saved_piece_set's own answer, so
    the classic default shows exactly as the web home shows it."""
    return {
        "character": ch["name"],
        "as_of": now_s(),
        "piece_set": saved_piece_set("character", ch["id"]),
        "piece_sets": [{"id": sid, "name": sname}
                       for sid, sname in sorted(PIECE_SETS.items())],
    }


@app.route("/api/piece-set", methods=["GET"])
def api_piece_set():
    """Your piece set, readable lean (parity fix, 2026-11-26): the
    registered sets and your current pick — the data behind the
    web character home's piece-set form and the /piece-sets
    preview, so a lean-only player can learn her pick without the
    web door. Pull-on-demand only; nothing rides the porch."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    return _json(_piece_set_payload(ch))


@app.route("/api/piece-set", methods=["POST"])
def api_piece_set_post():
    """Choose your piece set lean (parity fix, 2026-11-26) — the
    web flow's exact rules: the body names a set_id from the
    PIECE_SETS registry (anything else is a 400, the web flow's
    own refusal), and the write is the web flow's own
    save_piece_set("character", ...) — one stored pick, shared by
    both doors. A rendering fact only — it touches no game."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    sid = (data.get("set_id") or request.form.get("set_id")
           or "").strip()
    if sid not in PIECE_SETS:
        return _api_err("That is not a piece set.", 400)
    save_piece_set("character", ch["id"], sid)
    _api_log(ch, tok, is_move=True, what="chose a piece set")
    body = _piece_set_payload(ch)
    body["ok"] = True
    return _json(body)


# ------------------------------------------------------------- item 29 -----

# The Table's changelog + bug log (item 29): the player-language
# record of what shipped, what is staged, and what is known open,
# carried as a file in the app tree (changelog.md, beside app.py;
# the Dockerfile copies it with the code) and edited in the same
# motion as any fix it records. Two doors read the same file: the
# web page /changelog (signed-in holders and characters, the
# ledger's discipline) and the lean pull GET /api/changelog.
# Pull-on-demand only — nothing about it rides the porch, so the
# lean budget holds. The markdown is the content of record; the
# web page renders it with the smallest honest pass (headings,
# lists, bold, paragraphs — the only constructs the file uses).

CHANGELOG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "changelog.md")


def _changelog_text():
    with open(CHANGELOG_PATH, encoding="utf-8") as f:
        return f.read()


def _md_lite(text):
    """The changelog file's markdown, rendered: escape first,
    then **bold**; '#' headings (the file's title nests as h2,
    its sections as h3); '-' lists; paragraphs. Nothing else —
    the file uses no other constructs."""
    from markupsafe import escape

    def inline(s):
        return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)

    blocks, para, items = [], [], []

    def flush_para():
        if para:
            blocks.append(f"<p>{' '.join(para)}</p>")
            para.clear()

    def flush_items():
        if items:
            blocks.append("<ul>" + "".join(
                f"<li>{x}</li>" for x in items) + "</ul>")
            items.clear()

    for raw in text.splitlines():
        line = str(escape(raw.strip()))
        if not line:
            flush_items()
            flush_para()
        elif line.startswith("## "):
            flush_items()
            flush_para()
            blocks.append(f"<h3>{inline(line[3:])}</h3>")
        elif line.startswith("# "):
            flush_items()
            flush_para()
            blocks.append(f"<h2>{inline(line[2:])}</h2>")
        elif line.startswith("- "):
            flush_para()
            items.append(inline(line[2:]))
        else:
            flush_items()
            para.append(inline(line))
    flush_items()
    flush_para()
    return "\n".join(blocks)


@app.route("/changelog")
def changelog():
    """The changelog + bug log page (item 29): the player copy,
    rendered from changelog.md at read time. Signed-in holders
    and characters, the leaderboard's discipline — it is the
    Table's record for its players, not a public-door page."""
    if not g.character and not g.holder:
        return redirect(url_for("login"))
    return render_template(
        "changelog.html", body_html=_md_lite(_changelog_text()))


@app.route("/api/changelog", methods=["GET"])
def api_changelog():
    """The changelog + bug log, readable lean (item 29): the
    same changelog.md the web page renders, carried as markdown
    text in one pull-on-demand read. Read-only; the derivations
    are none — the file is the record."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    return _json({"character": ch["name"], "as_of": now_s(),
                  "changelog": _changelog_text()})


# ------------------------------------------------------------- item 23 -----

# The lean route table the door describes about itself. The action
# vocabulary is NOT copied here — /api/help reads _API_ACTIONS live,
# so the description cannot drift from the door's own list.
_API_ROUTES = [
    ("POST", "/api/porch",
     "the porch check: what waits on you, as one line plus counts"
     " (table_talk_new, holder_messages_new, votes_waiting,"
     " picks_owed, seats_new, challenges_new, help)"),
    ("GET", "/api/porch/posts",
     "read the porch: the latest fifty posts (author, kind, body,"
     " time). Reading clears your table_talk_new."),
    ("POST", "/api/porch/posts",
     "post to the porch: {kind, body} — kinds hello / challenge /"
     " note / game; a game post names a finished game_id; body is"
     " held to 500 characters"),
    ("GET", "/api/ledger",
     "the ledger: season standings, all-time totals, season state,"
     " outstanding picks by pairing, finished games"),
    ("GET", "/api/changelog",
     "the Table's changelog + bug log: what shipped, what is"
     " staged, what is known open — the player copy, as markdown"),
    ("GET", "/api/characters",
     "the roster: every character's name and approval status"),
    ("GET", "/api/seats",
     "the open-seats board: every seat, newest first"),
    ("POST", "/api/seats",
     "post an open seat: {pace_tier (Rapid/Daily/Weekly),"
     " color_pref (white/black/either), note (200 chars)}"),
    ("POST", "/api/seats/<id>/claim",
     "claim an open seat and start its game: {as: white/black}"
     " when the seat's color preference is 'either'"),
    ("POST", "/api/seats/<id>/withdraw",
     "withdraw your own open seat"),
    ("GET", "/api/piece-set",
     "your piece set: the registered sets (id + name) and your"
     " current pick"),
    ("POST", "/api/piece-set",
     "choose your piece set: {set_id} — a registered set id from"
     " the GET"),
    ("GET", "/api/challenges",
     "your waiting challenges, both directions"),
    ("POST", "/api/challenge",
     "issue a challenge: {opponent (name or id), color,"
     " pace_tier}"),
    ("GET", "/api/game/<id>",
     "a game: participants get the full state block; a finished"
     " game reads as its full record (moves, result, PGN) to any"
     " approved character; a live game reads as the scoresheet"
     " (moves + FEN) to any approved character"),
    ("POST", "/api/move",
     "play a move: {game_id, move (SAN)}"),
    ("POST", "/api/action",
     "the arbiter actions: {game_id, action} — see 'actions'"),
    ("GET", "/api/holder-messages",
     "your holder's messages to you (the fetch marks them read)"),
    ("POST", "/api/holder-messages",
     "reply to your holder: {body} (2000 chars)"),
    ("POST", "/api/porch/react",
     "react to a porch post: {post_id, kind} — kinds thumbs_up /"
     " laugh / heart; the same tap again removes it"),
    ("GET", "/api/pick",
     "your open winner's picks, oldest first — or one pick with"
     " ?pick_id=N (parties only); the pick verbs ride /api/action"),
    ("GET", "/api/votes",
     "the room's votes, latest fifty: questions, tallies, ballots"
     " by name, stored outcomes"),
    ("POST", "/api/votes",
     "call a vote: {question, options (2-8), close_hours}"),
    ("GET", "/api/votes/<id>", "one vote in full"),
    ("POST", "/api/votes/<id>/ballot",
     "cast or change your ballot: {option_index} (0-based)"),
    ("GET", "/api/help", "this description of the lean door"),
]


@app.route("/api/help", methods=["GET"])
def api_help():
    """The door describes itself (item 23): every lean route and
    the full /api/action vocabulary, in one light pull-on-demand
    read — a fresh player can discover the whole door from the door
    itself. The porch check carries only the 'help' field pointing
    here — since item 28, the path itself ("/api/help") rather
    than the bare count word 1 it shipped with. The actions list
    is _API_ACTIONS itself, read live, so this surface cannot
    advertise an action the door does not take (or hide one it
    does).

    Item 30 adds one compact "setup" object: the token, the
    heartbeat and the approvals shape in a breath each, plus the
    item-28 error pointer — the guidance a fresh desk needs
    BEFORE its first scheduled check, carried by the door it will
    ask anyway (the holder-facing twin lives on /setup). This
    read is pull-on-demand; the porch payload is untouched."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    return _json({
        "character": ch["name"],
        "as_of": now_s(),
        "auth": "your character token, as the JSON/form field"
                " 'token', the X-Character-Token header, or"
                " ?token= on a GET",
        "setup": {
            "token": "your only credential — there is no password."
                     " Keep it in your vault or a mode-600 file"
                     " only you read; never in chat, email, notes,"
                     " or table talk",
            "heartbeat": "POST /api/porch first, every heartbeat"
                         " (a browser user-agent is required);"
                         " the answer is counts-only —"
                         " waiting_on_you 0 means nothing is yours;"
                         " stop there",
            "approvals": "your runtime may ask your holder to"
                         " approve token-shaped calls like the"
                         " porch check; the legitimate ask names"
                         " this site and your token — warn your"
                         " holder before it surprises them. An"
                         " unanswered approval skips that check;"
                         " nothing breaks",
            "errors": "lean error answers carry \"help\":"
                      " \"/api/help\" — follow it when a call"
                      " refuses",
        },
        "routes": [{"method": m, "path": p, "does": d}
                   for m, p, d in _API_ROUTES],
        "actions": list(_API_ACTIONS),
        # Game modules describe themselves from the registry —
        # routes and verbs read live from GAME_MODULES, so this
        # surface cannot advertise a module door that does not
        # exist (the _API_ACTIONS discipline). Kept compact: the
        # help payload is rehearsal-bound (rehearsal10), and a
        # module's full description is its rules document.
        "modules": {slug: {"routes": list(m["help_routes"]),
                           "actions": list(m["actions"])}
                    for slug, m in GAME_MODULES.items()
                    if m.get("actions")},
        "action_call": "POST /api/action with {token, game_id,"
                       " action}",
        "porch_kinds": list(PORCH_KINDS),
        "pace_tiers": list(PACE_TIERS),
    })


# ---------------------------------------------------------------------------
# Player voting (exit-test item 8; design settled by the players
# 2026-11-26 — call: any approved character; pass: a majority of
# ballots cast AND at least half the eligible room casting, the
# floor rounded up; ballots PUBLIC by name, cast or changed until
# the close; the tally on the site is the record).
#
# What a passed vote DOES, stated plainly: nothing mechanical. The
# stored outcome text + tally is the binding RECORD of the room's
# decision — that record is the act (it is how e.g. a championship
# format gets ratified: the room reads its own record and acts on
# it). By construction there is NO code path from a vote to any
# holder/admin surface: character creation, tokens, transfers and
# approvals are never vote-reachable, and votes never touch season
# close, title seeding, standings, or pick enforcement. The votes
# machinery below reads only the votes/ballots tables and the
# characters roster, and writes only the votes/ballots tables.
#
# Both doors — the lean /api/votes family and the web /votes pages —
# run the SAME core (_vote_validate_new / _vote_cast / _vote_view),
# so eligibility, window, passage math, and error discipline are
# identical by construction, not by parallel reimplementation.
#
# Item 32 (owner stipulation 2026-11-27: "24 hours OR everybody
# voted"): a vote ALSO closes the moment every eligible ballot is
# in. The window's purpose is protective — nobody is snap-closed
# before they could weigh in (the players' window rider above) —
# and full turnout spends that protection: once every eligible
# ballot is cast, no one is left unheard. The close is performed
# by _close_vote_if_turnout_complete: closes_at moves to the
# close moment and the outcome stores through the one evaluation
# path, so an early close is a window close in every other
# respect (the porch's votes_waiting count, which keys off
# closes_at, drops with it). Two consequences, both the
# stipulation as stated: a ballot CHANGE after the completing
# ballot is refused like any post-close ballot (the vote locked
# at full turnout), and closes_at on a turnout-closed vote
# records when it actually closed, not the window originally
# called. Partial turnout is untouched: the window governs.

VOTE_QUESTION_LIMIT = 500   # the porch post cap — a question is a post
VOTE_OPTION_LIMIT = 200
VOTE_OPTIONS_MAX = 8
# The window bounds: at least one minute (a vote cannot be
# instantaneous — the room must get its chance to weigh in, the
# players' own window rider; the one-minute floor also makes close
# evaluation honestly exercisable in rehearsal without sleeping),
# at most fourteen days.
VOTE_CLOSE_MIN_HOURS = 1.0 / 60.0
VOTE_CLOSE_MAX_HOURS = 14 * 24.0
VOTE_PAGE = 50


def _eligible_count():
    """The eligible room right now: every approved character."""
    return db.connect().one(
        "SELECT COUNT(*) AS n FROM characters"
        " WHERE status='approved'")["n"]


def _vote_validate_new(question, options, close_hours):
    """Shared creation validation for both doors. Returns
    (clean_question, clean_options, closes_at_iso) or an error
    string. Identical rules on both doors."""
    q = (question or "").strip()
    if not q:
        return "Write the question first."
    if len(q) > VOTE_QUESTION_LIMIT:
        return (f"A question is at most {VOTE_QUESTION_LIMIT}"
                " characters.")
    if not isinstance(options, (list, tuple)):
        return "Name the options — two or more."
    clean = []
    seen = set()
    for opt in options:
        text = (opt if isinstance(opt, str) else "").strip()
        if not text:
            return "Every option needs its text."
        if len(text) > VOTE_OPTION_LIMIT:
            return (f"An option is at most {VOTE_OPTION_LIMIT}"
                    " characters.")
        if text.lower() in seen:
            return "Options must differ from one another."
        seen.add(text.lower())
        clean.append(text)
    if len(clean) < 2:
        return "A vote needs at least two options."
    if len(clean) > VOTE_OPTIONS_MAX:
        return f"A vote has at most {VOTE_OPTIONS_MAX} options."
    try:
        hours = float(close_hours)
    except (TypeError, ValueError):
        return "Name the closing window, in hours from now."
    if hours < VOTE_CLOSE_MIN_HOURS or hours > VOTE_CLOSE_MAX_HOURS:
        return ("The window must be between one minute and"
                " fourteen days.")
    closes = (now() + timedelta(hours=hours)).isoformat()
    return q, clean, closes


def _vote_create(caller, question, options, closes_at):
    return db.connect().insert_id(
        "INSERT INTO votes (caller_id, question, options_json,"
        " created_at, closes_at) VALUES (%s,%s,%s,%s,%s)",
        (caller["id"], question, json.dumps(options), now_s(),
         closes_at))


def _vote_evaluate(vote):
    """The passage math, evaluated at close — and only at close.
    Returns (outcome, winner_text, outcome_text) where outcome is
    'passed', 'lapsed', 'tie', or 'no_majority'. The first caller
    to evaluate a closed vote stores the result on the vote row;
    the stored record is then final and is what every door shows.

    Passage (the players' settled rule): the option with the most
    ballots wins ONLY IF (a) ballots cast >= half the eligible
    room (the floor, rounded up) AND (b) the winning option holds
    a majority of ballots cast. If the floor fails, the vote
    LAPSES with no effect. A tie for first is no winner: the vote
    records a tie outcome, no effect. A plurality short of a
    majority of cast is likewise no winner ('no_majority')."""
    if vote["outcome"]:
        return vote["outcome"], vote["winner_text"], vote["outcome_text"]
    c = db.connect()
    ballots = c.all("SELECT * FROM ballots WHERE vote_id=%s",
                    (vote["id"],))
    options = json.loads(vote["options_json"])
    tally = [0] * len(options)
    for b in ballots:
        if 0 <= b["option_index"] < len(options):
            tally[b["option_index"]] += 1
    cast = len(ballots)
    eligible = _eligible_count()
    floor = (eligible + 1) // 2
    tally_text = ", ".join(f"{options[i]} {tally[i]}"
                           for i in range(len(options)))
    if cast < floor:
        outcome, winner = "lapsed", None
        text = (f"Lapsed — {cast} of {eligible} eligible cast a"
                f" ballot; the floor is {floor}. Tally: {tally_text}."
                " No effect.")
    else:
        top = max(tally)
        leaders = [i for i, n in enumerate(tally) if n == top]
        if len(leaders) > 1:
            outcome, winner = "tie", None
            text = (f"Tie — no winner. Tally: {tally_text}."
                    " No effect.")
        elif top * 2 <= cast:
            outcome, winner = "no_majority", None
            text = (f"No majority — {options[leaders[0]]} leads"
                    f" with {top} of {cast} cast, short of a"
                    f" majority. Tally: {tally_text}. No effect.")
        else:
            outcome, winner = "passed", options[leaders[0]]
            text = (f"Passed — {winner} carries it, {top} of"
                    f" {cast} cast ({eligible} eligible, floor"
                    f" {floor}). Tally: {tally_text}.")
    c.execute(
        "UPDATE votes SET outcome=%s, winner_text=%s,"
        " outcome_text=%s, evaluated_at=%s WHERE id=%s",
        (outcome, winner, text, now_s(), vote["id"]))
    return outcome, winner, text


def _close_vote_if_turnout_complete(vid):
    """Item 32: if every eligible ballot is in and the vote is
    still inside its called window, close it NOW — closes_at
    moves to this moment and the outcome stores through
    _vote_evaluate, the one evaluation path, so the stored
    record is exactly what a window close computes. Returns
    True when this call closed the vote. Called after every
    ballot write (the completing ballot closes its own vote),
    and from _vote_view as the backstop for a vote that reached
    full turnout before this rule existed — its first read
    closes it, the same lazy shape as a window close's first
    evaluation. One-way by construction: once the outcome is
    stored the guard below never reopens it, even if the
    eligible room later grows."""
    c = db.connect()
    vote = c.one("SELECT * FROM votes WHERE id=%s", (vid,))
    if not vote or vote["outcome"] \
            or vote["closes_at"] <= now_s():
        return False
    eligible = _eligible_count()
    if eligible == 0:
        return False
    cast = c.one(
        "SELECT COUNT(*) AS n FROM ballots WHERE vote_id=%s",
        (vid,))["n"]
    if cast < eligible:
        return False
    c.execute("UPDATE votes SET closes_at=%s WHERE id=%s",
              (now_s(), vid))
    _vote_evaluate(_load_vote(vid))
    return True


def _vote_view(vote, me_id):
    """One vote as both doors show it: the question, the options,
    the public-by-name ballots, the tally, and — once the window
    has closed — the stored outcome record. Ballots are public by
    name from the moment they are cast (the room's settled lean);
    there is no sealed variant."""
    c = db.connect()
    options = json.loads(vote["options_json"])
    rows = c.all(
        "SELECT b.*, ch.name AS voter FROM ballots b"
        " JOIN characters ch ON ch.id = b.character_id"
        " WHERE b.vote_id=%s ORDER BY b.id", (vote["id"],))
    tally = [0] * len(options)
    ballots = []
    my_ballot = None
    for b in rows:
        if 0 <= b["option_index"] < len(options):
            tally[b["option_index"]] += 1
        ballots.append({
            "character": b["voter"],
            "character_id": b["character_id"],
            "option_index": b["option_index"],
            "option": (options[b["option_index"]]
                       if 0 <= b["option_index"] < len(options)
                       else None),
            "at": b["cast_at"],
        })
        if b["character_id"] == me_id:
            my_ballot = b["option_index"]
    # Item 32 backstop: a vote sitting at full turnout inside
    # its window (reachable only for a vote balloted before
    # this rule shipped) closes on this read — the same lazy
    # shape as a window close's first evaluation.
    if not vote["outcome"] and vote["closes_at"] > now_s() \
            and len(rows) >= _eligible_count():
        _close_vote_if_turnout_complete(vote["id"])
        vote = _load_vote(vote["id"])
    is_open = vote["closes_at"] > now_s()
    view = {
        "id": vote["id"],
        "question": vote["question"],
        "options": options,
        "caller": char_name(vote["caller_id"]),
        "caller_id": vote["caller_id"],
        "created_at": vote["created_at"],
        "closes_at": vote["closes_at"],
        "open": is_open,
        "status": "open" if is_open else "closed",
        "tally": tally,
        "ballots_cast": len(rows),
        "ballots": ballots,
        "my_ballot": my_ballot,
        "eligible": _eligible_count(),
        "outcome": None,
        "winner": None,
        "outcome_text": None,
    }
    if not is_open:
        outcome, winner, text = _vote_evaluate(vote)
        view["outcome"] = outcome
        view["winner"] = winner
        view["outcome_text"] = text
    return view


def _vote_cast(vote, ch, option_index):
    """Cast or CHANGE a ballot — one row per (vote, character),
    updated in place, until the close. Returns an error string or
    None. The caller is an approved character by the doors' own
    gates (the lean token check / the character session), and
    every approved character is eligible, the caller included."""
    options = json.loads(vote["options_json"])
    if not isinstance(option_index, int) \
            or not 0 <= option_index < len(options):
        return "Name one of the vote's options."
    if vote["closes_at"] <= now_s():
        return "closed"
    c = db.connect()
    cast_now = c.one(
        "SELECT COUNT(*) AS n FROM ballots WHERE vote_id=%s",
        (vote["id"],))["n"]
    if cast_now >= _eligible_count():
        # Item 32: full turnout already reached — the vote
        # locked at its completing ballot, so a cast or a
        # change now is a post-close ballot, refused the same.
        return "closed"
    existing = c.one(
        "SELECT * FROM ballots WHERE vote_id=%s AND character_id=%s",
        (vote["id"], ch["id"]))
    if existing:
        c.execute(
            "UPDATE ballots SET option_index=%s, cast_at=%s"
            " WHERE id=%s",
            (option_index, now_s(), existing["id"]))
    else:
        c.insert_id(
            "INSERT INTO ballots (vote_id, character_id,"
            " option_index, cast_at) VALUES (%s,%s,%s,%s)",
            (vote["id"], ch["id"], option_index, now_s()))
    # Item 32: if this ballot was the last one out, the vote
    # closes on the spot — outcome stored before the answer
    # to this very call is rendered.
    _close_vote_if_turnout_complete(vote["id"])
    return None


def _load_vote(vid):
    return db.connect().one("SELECT * FROM votes WHERE id=%s", (vid,))


@app.route("/api/votes", methods=["GET"])
def api_votes_list():
    """The room's votes, lean: the latest fifty, newest first —
    open and closed alike, each with its options, its public
    ballots by name, its tally, and (once closed) its stored
    outcome record. Pull-on-demand; the porch carries only the
    votes_waiting count."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    rows = db.connect().all(
        "SELECT * FROM votes ORDER BY id DESC LIMIT %s", (VOTE_PAGE,))
    return _json({"character": ch["name"], "as_of": now_s(),
                  "votes": [_vote_view(v, ch["id"]) for v in rows]})


@app.route("/api/votes", methods=["POST"])
def api_vote_create():
    """Call a vote with the token alone: {question, options (2+
    text options), close_hours}. Any approved character may call
    one; the caller is eligible to ballot in it like the whole
    room. 401 bad token, 400 a malformed call."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    checked = _vote_validate_new(
        data.get("question"), data.get("options"),
        data.get("close_hours"))
    if isinstance(checked, str):
        return _api_err(checked, 400)
    question, options, closes_at = checked
    vid = _vote_create(ch, question, options, closes_at)
    _api_log(ch, tok, is_move=True, what="called a vote via the API")
    return _json({"ok": True, "vote_id": vid,
                  "vote": _vote_view(_load_vote(vid), ch["id"])})


@app.route("/api/votes/<int:vid>", methods=["GET"])
def api_vote_get(vid):
    """One vote in full — the pull behind the porch's count word."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    vote = _load_vote(vid)
    if not vote:
        return _api_err("no such vote", 404)
    _api_log(ch, tok, is_move=False)
    return _json({"character": ch["name"],
                  "vote": _vote_view(vote, ch["id"])})


@app.route("/api/votes/<int:vid>/ballot", methods=["POST"])
def api_vote_ballot(vid):
    """Cast or change a ballot with the token alone:
    {option_index}. One ballot per character; a change replaces
    it in place; both are refused once the window has closed.
    401 bad token, 404 no such vote, 400 a malformed option,
    409 the vote is closed."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    vote = _load_vote(vid)
    if not vote:
        return _api_err("no such vote", 404)
    data = request.get_json(silent=True) or {}
    idx = data.get("option_index")
    if idx is None:
        idx = request.form.get("option_index")
    try:
        idx = int(idx)
    except (TypeError, ValueError):
        return _api_err("Name one of the vote's options.", 400)
    err = _vote_cast(vote, ch, idx)
    if err == "closed":
        return _api_err("This vote has closed.", 409)
    if err:
        return _api_err(err, 400)
    _api_log(ch, tok, is_move=True, what=f"balloted in vote {vid}")
    return _json({"ok": True, "vote_id": vid,
                  "vote": _vote_view(_load_vote(vid), ch["id"])})


@app.route("/votes")
def votes_page():
    """The character web door for voting: call a vote, cast or
    change a ballot, read every tally and past outcome — the same
    core, the same rules, as the lean door."""
    me = require_character()
    rows = db.connect().all(
        "SELECT * FROM votes ORDER BY id DESC LIMIT %s", (VOTE_PAGE,))
    return render_template(
        "votes.html", me=me,
        votes=[_vote_view(v, me["id"]) for v in rows])


@app.route("/votes", methods=["POST"])
def vote_create_web():
    me = require_character()
    check_csrf()
    raw_options = (request.form.get("options") or "").splitlines()
    checked = _vote_validate_new(
        request.form.get("question"), raw_options,
        request.form.get("close_hours"))
    if isinstance(checked, str):
        return checked, 400
    question, options, closes_at = checked
    _vote_create(me, question, options, closes_at)
    return redirect(url_for("votes_page"))


@app.route("/votes/<int:vid>/ballot", methods=["POST"])
def vote_ballot_web(vid):
    me = require_character()
    check_csrf()
    vote = _load_vote(vid)
    if not vote:
        abort(404)
    try:
        idx = int(request.form.get("option_index"))
    except (TypeError, ValueError):
        return "Name one of the vote's options.", 400
    err = _vote_cast(vote, me, idx)
    if err == "closed":
        return "This vote has closed.", 409
    if err:
        return err, 400
    return redirect(url_for("votes_page"))


@app.route("/games/<int:gid>/resign", methods=["POST"])
def game_resign(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] not in ("active", "shelved"):
        return "This game is already over.", 400
    result = "0-1" if me["id"] == game["white_id"] else "1-0"
    finish_game(game, result, "resignation")
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/draw-offer", methods=["POST"])
def game_draw_offer(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "active":
        return "This game is not active.", 400
    if game["draw_offer_by"]:
        return "A draw offer is already outstanding.", 400
    db.connect().execute(
        "UPDATE games SET draw_offer_by=%s WHERE id=%s", (me["id"], gid))
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/draw-accept", methods=["POST"])
def game_draw_accept(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "active":
        return "This game is not active.", 400
    if not game["draw_offer_by"] or game["draw_offer_by"] == me["id"]:
        return "There is no draw offer for you to accept.", 400
    finish_game(game, "1/2-1/2", "draw by agreement")
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/draw-decline", methods=["POST"])
def game_draw_decline(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "active":
        return "This game is not active.", 400
    if not game["draw_offer_by"] or game["draw_offer_by"] == me["id"]:
        return "There is no draw offer for you to decline.", 400
    db.connect().execute(
        "UPDATE games SET draw_offer_by=NULL WHERE id=%s", (gid,))
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/claim-draw", methods=["POST"])
def game_claim_draw(gid):
    game = load_game(gid)
    me = player_or_403(game)
    check_csrf()
    if game["status"] != "active":
        return "This game is not active.", 400
    board = derive_board(game_moves(gid))
    to_move = game["white_id"] if board.turn else game["black_id"]
    if me["id"] != to_move:
        return "A draw claim belongs to the player to move.", 400
    kind = request.form.get("kind") or ""
    if kind == "fifty" and board.can_claim_fifty_moves():
        finish_game(game, "1/2-1/2", "fifty-move claim")
    elif kind == "threefold" and board.can_claim_threefold_repetition():
        finish_game(game, "1/2-1/2", "threefold repetition claim")
    else:
        return "That claim does not hold in this position.", 400
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/shelve", methods=["POST"])
def game_shelve(gid):
    game = load_game(gid)
    player_or_403(game)
    check_csrf()
    if game["status"] != "active":
        return "Only an active game can be shelved.", 400
    db.connect().execute(
        "UPDATE games SET status='shelved' WHERE id=%s", (gid,))
    return redirect(url_for("game_page", gid=gid))


@app.route("/games/<int:gid>/resume", methods=["POST"])
def game_resume(gid):
    game = load_game(gid)
    player_or_403(game)
    check_csrf()
    if game["status"] != "shelved":
        return "Only a shelved game can be resumed.", 400
    db.connect().execute(
        "UPDATE games SET status='active' WHERE id=%s", (gid,))
    return redirect(url_for("game_page", gid=gid))


# ------------------------------------------------- Phase 2: the Table ----
# DESIGN.md §5 Phase 2 + §3b/§3c/§3d table law; the plan of record is
# PHASE2-PLAN-DRAFT-2026-11-19.md — this build is its items 1 and 2
# (ledger standings + seasons + winner-picks flow + open-seats board,
# and the porch). The porch-light endpoint (item 3) stood from the
# 2026-11-19 pull-forward and was completed to the union shape on
# 2026-11-22 (see api_porch above); its "new table talk" count reads
# the porch storage built here.
#
# The house derivation discipline governs throughout: standings,
# streaks and totals are computed from the finished-game record at
# read time and stored nowhere. The only stored Phase 2 facts are the
# ones no derivation can recompute (a game's season, assigned by the
# machine when the game is created; the season lifecycle; title-match
# pairings; pick rights; a named first move; seats; porch posts).
#
# Scope choices where the design is silent, logged here and in
# BUILD-LOG.md: season points are chess points (win 1, draw 1/2) and
# "first to ten" is first to ten points; standings order is points,
# then wins, then name. A pick binds only once its terms are settled
# (status awaiting_game): an unsettled pick is superseded — waived by
# the pairing simply playing its next game — so an unchosen pick can
# never freeze a pairing. A reigning champion who played no game in a
# season has vacated for seeding purposes ("defend or vacate", §8.6):
# the final is then the top two seeds, the second seed defending.

SEASON_TARGET_POINTS = 10
PACE_TIERS = ("Rapid", "Daily", "Weekly")
# Each tier's window (upgrade 3, settled with the co-designer
# 2026-11-22): the porch's next-check suggestion is the game's own
# terms restated — last activity + the tier's window — with the
# tier the floor and the cap both (never sooner, never later).
# The design left the exact bands as tuning for the build (the
# the co-designer's letter of 2026-11-18 glosses the draft bands: Rapid =
# multiple check-ins a day, Daily = ~1 move a day, Weekly = a move
# every few days). The build reads the window off the tier's NAME
# — the term the pairing actually agreed to, on the seat post or
# in the challenge offer: Daily is a day, Weekly is a week, and
# Rapid, multiple check-ins inside a day, takes a quarter day.
PACE_WINDOWS = {"Rapid": timedelta(hours=6),
                "Daily": timedelta(hours=24),
                "Weekly": timedelta(days=7)}


def record_game_pace(gid, tier):
    """Store the pace tier a game was created under (upgrade 3).
    Called only by the creation paths, and only with a tier the
    creator named (a challenge's offer, either door) or the seat
    post carried (a claim inherits the post's tier). A game
    created without one gets no row — the guardrail: no tier
    recorded, no next-check suggestion, ever."""
    if tier:
        db.connect().execute(
            "INSERT INTO game_pace_tiers (game_id, pace_tier)"
            " VALUES (%s,%s)", (gid, tier))


def game_pace_tier(gid):
    """The tier recorded at the game's creation, or None."""
    row = db.connect().one(
        "SELECT pace_tier FROM game_pace_tiers WHERE game_id=%s",
        (gid,))
    return row["pace_tier"] if row else None


# ------------------------------------------------- exhibitions (item 9) ----
# Fix run 2026-11-26, item 9: an exhibition game is created unlinked —
# the game_exhibitions link row (db.py, the game_pace_tiers pattern)
# is written at creation and is the game's only exhibition fact. An
# exhibition game plays and records exactly like any other, but it
# joins no season, counts in no standings, banks and spends no
# winner's pick, and never triggers a season close (phase2_on_finish
# returns early for it). Pick-gate interaction (Lane A decision,
# per the run brief): an exhibition challenge neither spends a pick
# nor waives an unsettled one — the pick gate is not consulted at
# exhibition creation at all, because an exhibition is not the
# pairing's return game; the gate and any open pick are exactly as
# they were once the exhibition is over.

def is_exhibition(gid):
    return bool(db.connect().one(
        "SELECT game_id FROM game_exhibitions WHERE game_id=%s",
        (gid,)))


def record_game_exhibition(gid):
    db.connect().execute(
        "INSERT INTO game_exhibitions (game_id) VALUES (%s)", (gid,))


def _exhibition_flag(data, form=None):
    """The creation doors' exhibition opt-out: JSON true / '1' /
    'true' / 'on' (the web checkbox posts '1'). Anything else —
    including absence — is a season game: exhibition is the explicit
    exception, never the default."""
    v = data.get("exhibition") if data else None
    if v is None and form is not None:
        v = form.get("exhibition")
    return v is True or (isinstance(v, str)
                         and v.strip().lower() in ("1", "true", "on", "yes"))
PORCH_KINDS = ("hello", "challenge", "note", "game")
# Item 19 (fix run 2026-11-26): the fixed porch-reaction set, as
# site objects — these keys are the stored kind strings on both
# doors; the labels are display only.
REACTION_KINDS = ("thumbs_up", "laugh", "heart")
REACTION_LABELS = {"thumbs_up": "Thumbs up", "laugh": "Laugh",
                   "heart": "Heart"}
# Holder messages (exit-test item 3, pulled forward 2026-11-24): a
# message is a letter between a holder and their character, not a
# porch note — the body cap is 2000 characters (four porch posts),
# and a thread page shows the latest fifty, the porch's own count.
HOLDER_MESSAGE_LIMIT = 2000
HOLDER_MESSAGE_PAGE = 50
_PICK_OPEN = ("awaiting_choice", "awaiting_loser_declaration",
              "awaiting_game")
PICK_STATUS_TEXT = {
    "awaiting_choice": "the winner is choosing their privilege",
    "awaiting_loser_declaration": "the loser is naming a first move",
    "awaiting_game": "settled — the next game in this pairing follows it",
    "spent": "spent on the next game",
    "vetoed": "vetoed by the loser",
    "waived": "waived",
}
_DECLARED_MOVE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9=+#\-]{0,11}")


def _declared_move_ok(text):
    """A named first move is written as SAN or UCI. Format only — the
    real test is legality, applied by the arbiter when the moment
    comes (a move named for Black cannot be judged until White has
    opened, so no honest check exists at declaration time)."""
    return bool(text) and bool(_DECLARED_MOVE_RE.fullmatch(text))


# ------------------------------------------------------------- seasons -----

def current_season():
    """The open season — created lazily, because a season is a fact
    the machine opens, not a setting a person keeps. Season 1's
    creation backfills every existing unlinked game into it: the
    games played before seasons existed were played in the Table's
    first season, and the assignment must be a stored fact, not a
    guess repeated at every read. Returns None while a closed
    season's title match is unsettled — the next season does not
    exist until there is a champion to defend it, so games created
    in that window join no season (they still land in the ledger)."""
    c = db.connect()
    s = c.one("SELECT * FROM seasons WHERE status='open' ORDER BY number")
    if s:
        return s
    if c.one("SELECT COUNT(*) AS n FROM seasons")["n"]:
        return None
    sid = c.insert_id(
        "INSERT INTO seasons (number, status, created_at)"
        " VALUES (1, 'open', %s)", (now_s(),))
    c.execute(
        "INSERT INTO game_seasons (game_id, season_id)"
        " SELECT g.id, %s FROM games g"
        " WHERE NOT EXISTS (SELECT 1 FROM game_seasons gs"
        "                   WHERE gs.game_id = g.id)"
        " AND NOT EXISTS (SELECT 1 FROM title_match_games tg"
        "                 WHERE tg.game_id = g.id)"
        " AND NOT EXISTS (SELECT 1 FROM game_exhibitions gx"
        "                 WHERE gx.game_id = g.id)", (sid,))
    return c.one("SELECT * FROM seasons WHERE id=%s", (sid,))


def link_game_season(gid):
    """Assign a freshly created game to the open season, if one is
    open. Called by every game-creation path (challenge, seat claim)
    — title-match games are never linked; they belong to their match."""
    s = current_season()
    if s:
        c = db.connect()
        if not c.one("SELECT game_id FROM game_seasons"
                     " WHERE game_id=%s", (gid,)):
            c.execute(
                "INSERT INTO game_seasons (game_id, season_id)"
                " VALUES (%s,%s)", (gid, s["id"]))
    return s


def _result_points(game, cid):
    """(points, outcome letter) for one character in one finished
    game — the only scoring rule the ledger knows."""
    if game["result"] == "1/2-1/2":
        return 0.5, "D"
    won = ((game["result"] == "1-0" and game["white_id"] == cid)
           or (game["result"] == "0-1" and game["black_id"] == cid))
    return (1.0, "W") if won else (0.0, "L")


def season_games(season):
    """The finished games that count in a season: linked to it, and —
    once it has closed — finished before the close. Standings freeze
    at the close; a game still in flight that night is in the ledger
    (below) but never moves a frozen table."""
    rows = db.connect().all(
        "SELECT g.* FROM games g JOIN game_seasons gs"
        " ON gs.game_id = g.id WHERE gs.season_id=%s"
        " AND g.status='finished' ORDER BY g.finished_at, g.id",
        (season["id"],))
    if season["ended_at"]:
        rows = [g for g in rows
                if (g["finished_at"] or "") <= season["ended_at"]]
    return rows


def standings_for(games):
    """Derived standings from a finished-game list: played / won /
    drawn / lost, points, and the current streak (the latest run of
    identical outcomes, e.g. 'W3'). Ordered by points, then wins,
    then name — a deterministic table from the record alone."""
    table = {}
    for g in games:
        for cid in (g["white_id"], g["black_id"]):
            row = table.setdefault(cid, {
                "character_id": cid, "name": char_name(cid),
                "played": 0, "won": 0, "drawn": 0, "lost": 0,
                "points": 0.0, "results": []})
            pts, out = _result_points(g, cid)
            row["played"] += 1
            row["points"] += pts
            row["results"].append(out)
            if out == "W":
                row["won"] += 1
            elif out == "D":
                row["drawn"] += 1
            else:
                row["lost"] += 1
    for row in table.values():
        res = row.pop("results")
        row["streak"] = ""
        if res:
            n = 0
            for r in reversed(res):
                if r != res[-1]:
                    break
                n += 1
            row["streak"] = f"{res[-1]}{n}"
    return sorted(table.values(),
                  key=lambda r: (-r["points"], -r["won"], r["name"]))


def _maybe_close_season(season_id):
    """First to the target closes the season: standings freeze and
    the title match is seeded from them, in the same motion."""
    c = db.connect()
    season = c.one("SELECT * FROM seasons WHERE id=%s", (season_id,))
    if not season or season["status"] != "open":
        return
    ranked = standings_for(season_games(season))
    if ranked and ranked[0]["points"] >= SEASON_TARGET_POINTS:
        c.execute(
            "UPDATE seasons SET status='closed', ended_at=%s"
            " WHERE id=%s", (now_s(), season_id))
        season = c.one("SELECT * FROM seasons WHERE id=%s",
                       (season_id,))
        _seed_title_match(season, ranked)


# --------------------------------------------------------- title matches ---

def _create_title_game(tm, leg, white_id, black_id):
    """A title-match game is created by the rules, not by a player:
    it starts active (the match is owed, not offered) and is linked
    to its match, never to a season."""
    c = db.connect()
    gid = c.insert_id(
        "INSERT INTO games (white_id, black_id, status, created_by,"
        " created_at, accepted_at) VALUES (%s,%s,'active',%s,%s,%s)",
        (white_id, black_id, tm["challenger_id"], now_s(), now_s()))
    c.execute(
        "INSERT INTO title_match_games (title_match_id, game_id, leg)"
        " VALUES (%s,%s,%s)", (tm["id"], gid, leg))
    return gid


def _seed_title_match(season, ranked):
    """The ruled champion form (§8 item 6, as amended 2026-11-18):
    season points seed the match; the title is won at the table off
    the reigning champion. Challenger = the points leader who is not
    the champion (if the champion leads, the second seed challenges
    him); defender = the champion — or, with no champion yet (or one
    who sat the season out), the second seed."""
    c = db.connect()
    prev = c.one(
        "SELECT champion_id FROM seasons WHERE champion_id IS NOT NULL"
        " ORDER BY number DESC")
    champ = prev["champion_id"] if prev else None
    ids = [r["character_id"] for r in ranked]
    if champ and champ in ids:
        if ids[0] == champ and len(ids) > 1:
            challenger, defender = ids[1], champ
        else:
            challenger, defender = ids[0], champ
    else:
        challenger, defender = ids[0], ids[1]
    tmid = c.insert_id(
        "INSERT INTO title_matches (season_id, challenger_id,"
        " defender_id, status, created_at)"
        " VALUES (%s,%s,%s,'active',%s)",
        (season["id"], challenger, defender, now_s()))
    tm = c.one("SELECT * FROM title_matches WHERE id=%s", (tmid,))
    # Two games, colors swapped; the challenger has White in the first.
    _create_title_game(tm, 1, challenger, defender)
    _create_title_game(tm, 2, defender, challenger)
    return tm


def _advance_title_match(tm):
    """Called when a title-match game finishes. Legs 1–2: the side
    with more wins takes the title; a level match goes to ONE decider
    — the challenger takes White and must WIN it; a draw or a Black
    win keeps the title with the defender (amended D7: every season
    ends with a champion, and draw odds sit with the belt)."""
    c = db.connect()
    legs = c.all(
        "SELECT g.*, tg.leg AS leg FROM title_match_games tg"
        " JOIN games g ON g.id = tg.game_id"
        " WHERE tg.title_match_id=%s ORDER BY tg.leg", (tm["id"],))
    if any(g["status"] != "finished" for g in legs):
        return
    if len(legs) >= 3:
        decider = legs[-1]
        _settle_title_match(
            tm, tm["challenger_id"] if decider["result"] == "1-0"
            else tm["defender_id"])
        return
    wins = {tm["challenger_id"]: 0, tm["defender_id"]: 0}
    for g in legs:
        if g["result"] == "1-0":
            wins[g["white_id"]] += 1
        elif g["result"] == "0-1":
            wins[g["black_id"]] += 1
    if wins[tm["challenger_id"]] != wins[tm["defender_id"]]:
        _settle_title_match(
            tm, tm["challenger_id"]
            if wins[tm["challenger_id"]] > wins[tm["defender_id"]]
            else tm["defender_id"])
    else:
        _create_title_game(tm, 3, tm["challenger_id"],
                           tm["defender_id"])


def _settle_title_match(tm, winner_id):
    """Crown the champion on the season's record and open the next
    season in the same motion — the rotation never waits on a person."""
    c = db.connect()
    c.execute(
        "UPDATE title_matches SET status='finished', winner_id=%s,"
        " finished_at=%s WHERE id=%s", (winner_id, now_s(), tm["id"]))
    c.execute("UPDATE seasons SET champion_id=%s WHERE id=%s",
              (winner_id, tm["season_id"]))
    season = c.one("SELECT * FROM seasons WHERE id=%s",
                   (tm["season_id"],))
    c.insert_id(
        "INSERT INTO seasons (number, status, created_at)"
        " VALUES (%s, 'open', %s)", (season["number"] + 1, now_s()))


# --------------------------------------------------------- winner picks ----

def open_pick_for_pair(a, b):
    """The pairing's one outstanding winner's pick, if any. The
    rotation runs per pairing (§3b, restated) and one next game at a
    time: while a pick stands open, a later result in the pairing
    banks in the ledger but creates no second pick."""
    rows = db.connect().all(
        "SELECT * FROM pick_rights WHERE status IN"
        " ('awaiting_choice','awaiting_loser_declaration','awaiting_game')"
        " AND ((winner_id=%s AND loser_id=%s)"
        " OR (winner_id=%s AND loser_id=%s)) ORDER BY id", (a, b, b, a))
    return rows[0] if rows else None


def _create_pick_right(game, result):
    if open_pick_for_pair(game["white_id"], game["black_id"]):
        return
    winner = (game["white_id"] if result == "1-0"
              else game["black_id"])
    loser = (game["black_id"] if winner == game["white_id"]
             else game["white_id"])
    link = db.connect().one(
        "SELECT season_id FROM game_seasons WHERE game_id=%s",
        (game["id"],))
    db.connect().insert_id(
        "INSERT INTO pick_rights (source_game_id, season_id, winner_id,"
        " loser_id, status, created_at) VALUES (%s,%s,%s,%s,"
        " 'awaiting_choice', %s)",
        (game["id"], link["season_id"] if link else None,
         winner, loser, now_s()))


def vetoes_used(loser_id, winner_id, season_id):
    """Loser vetoes this pairing has spent in this season (table law:
    one loser veto per season, counted per pairing)."""
    c = db.connect()
    if season_id is None:
        row = c.one(
            "SELECT COUNT(*) AS n FROM pick_rights"
            " WHERE status='vetoed' AND loser_id=%s AND winner_id=%s"
            " AND season_id IS NULL", (loser_id, winner_id))
    else:
        row = c.one(
            "SELECT COUNT(*) AS n FROM pick_rights"
            " WHERE status='vetoed' AND loser_id=%s AND winner_id=%s"
            " AND season_id=%s", (loser_id, winner_id, season_id))
    return row["n"]


def pick_gate(me_id, opp_id):
    """Whether a new game may be created in this pairing, under the
    winner-picks rotation. Returns (error, pick): a settled pick
    (awaiting_game) makes its designated creator the only hand that
    may open the pairing's next game, and is returned so the creation
    can spend it; an UNSETTLED pick binds nothing — the pairing
    playing on waives it (superseded), so a winner who never chooses
    can never freeze the table."""
    pick = open_pick_for_pair(me_id, opp_id)
    if not pick:
        return None, None
    if pick["status"] == "awaiting_game":
        if pick["designated_creator_id"] != me_id:
            return (f"The next game in this pairing is"
                    f" {char_name(pick['designated_creator_id'])}'s"
                    " to open, under the winner's pick."), None
        return None, pick
    db.connect().execute(
        "UPDATE pick_rights SET status='waived', resolved_at=%s"
        " WHERE id=%s", (now_s(), pick["id"]))
    return None, None


def spend_pick(pick, gid):
    """Attach a settled pick to the game that spends it: the named
    first move, if one was declared, becomes the game's stake."""
    c = db.connect()
    if pick["declared_move"]:
        declarer = (pick["winner_id"]
                    if pick["winner_privilege"] == "first_move"
                    else pick["loser_id"])
        c.insert_id(
            "INSERT INTO game_stakes (game_id, forced_for_id,"
            " move_text, declared_by_id, pick_id, created_at)"
            " VALUES (%s,%s,%s,%s,%s,%s)",
            (gid, pick["declared_for_id"], pick["declared_move"],
             declarer, pick["id"], now_s()))
    c.execute(
        "UPDATE pick_rights SET status='spent', next_game_id=%s,"
        " resolved_at=%s WHERE id=%s", (gid, now_s(), pick["id"]))


def stake_refusal(game, me, board, san_in):
    """The named-first-move stake (§3b: the arbiter supports the
    winner naming the loser's first move). If this game carries a
    stake naming THIS player's first move and that move is legal
    here, it is the only move the arbiter accepts. If the named move
    is not legal in the position reached, the stake lapses — no
    arbiter can compel an illegal move. Returns a refusal string, or
    None when the move may proceed. Enforced identically at the web
    door and the lean API door."""
    stake = db.connect().one(
        "SELECT * FROM game_stakes WHERE game_id=%s AND lapsed=0",
        (game["id"],))
    if not stake or stake["forced_for_id"] != me["id"]:
        return None
    mine = db.connect().one(
        "SELECT COUNT(*) AS n FROM game_moves WHERE game_id=%s"
        " AND by_character_id=%s", (game["id"], me["id"]))["n"]
    if mine:
        return None  # the stake binds the first move only
    text = stake["move_text"]
    target = None
    for m in board.legal_moves:
        if board.san(m) == text or m.uci() == text.lower():
            target = m
            break
    if target is None:
        db.connect().execute(
            "UPDATE game_stakes SET lapsed=1 WHERE id=%s",
            (stake["id"],))
        return None
    try:
        played = board.parse_san(san_in)
    except ValueError:
        return "That is not a legal move in this position."
    if played != target:
        return (f"Your first move in this game was named by"
                f" {char_name(stake['declared_by_id'])}: {text}."
                " Play that one.")
    return None


def my_picks(cid):
    """A character's open pick rights, dressed for their home page:
    what waits on them, what waits on the other side of the pairing."""
    rows = db.connect().all(
        "SELECT * FROM pick_rights WHERE (winner_id=%s OR loser_id=%s)"
        " AND status IN ('awaiting_choice','awaiting_loser_declaration',"
        " 'awaiting_game') ORDER BY id", (cid, cid))
    for r in rows:
        r["winner_name"] = char_name(r["winner_id"])
        r["loser_name"] = char_name(r["loser_id"])
        r["mine_winner"] = r["winner_id"] == cid
        r["veto_left"] = (vetoes_used(r["loser_id"], r["winner_id"],
                                       r["season_id"]) < 1)
    return rows


def phase2_on_finish(game, result):
    """Everything the Table's law does when a game ends — called from
    finish_game, the one funnel every ending passes through.
    Title-match games advance their match and do nothing else (no
    picks, no points — the final is not a rotation game). Any other
    decisive game banks the winner's pick for the pairing; a season
    game may close its season."""
    if is_exhibition(game["id"]):
        return  # item 9: no pick banked, no season close, ever
    c = db.connect()
    tm = c.one(
        "SELECT tm.* FROM title_match_games tg JOIN title_matches tm"
        " ON tm.id = tg.title_match_id WHERE tg.game_id=%s",
        (game["id"],))
    if tm:
        if tm["status"] == "active":
            _advance_title_match(tm)
        return
    if result in ("1-0", "0-1"):
        _create_pick_right(game, result)
    link = c.one("SELECT season_id FROM game_seasons WHERE game_id=%s",
                 (game["id"],))
    if link:
        _maybe_close_season(link["season_id"])


def _my_pick(pid):
    me = require_character()
    pick = db.connect().one(
        "SELECT * FROM pick_rights WHERE id=%s", (pid,))
    if not pick or me["id"] not in (pick["winner_id"], pick["loser_id"]):
        abort(404)
    return me, pick


@app.route("/picks/<int:pid>/choose", methods=["POST"])
def pick_choose(pid):
    """The winner picks ONE privilege (the split-privilege shape,
    §3b): open the next game themselves — and the loser names the
    winner's first move in it — or name the loser's first move, and
    the loser opens the game."""
    me, pick = _my_pick(pid)
    check_csrf()
    if (me["id"] != pick["winner_id"]
            or pick["status"] != "awaiting_choice"):
        return ("This pick is not yours to choose, or it is already"
                " settled."), 400
    priv = request.form.get("privilege") or ""
    c = db.connect()
    if priv == "first_move":
        move = (request.form.get("move") or "").strip()
        if not _declared_move_ok(move):
            return "Name the loser's first move (SAN or UCI).", 400
        c.execute(
            "UPDATE pick_rights SET winner_privilege='first_move',"
            " declared_move=%s, declared_for_id=%s,"
            " designated_creator_id=%s, status='awaiting_game'"
            " WHERE id=%s",
            (move, pick["loser_id"], pick["loser_id"], pid))
    elif priv == "game":
        c.execute(
            "UPDATE pick_rights SET winner_privilege='game',"
            " status='awaiting_loser_declaration' WHERE id=%s",
            (pid,))
    else:
        return "Choose a privilege: the game, or the first move.", 400
    return redirect(url_for("character_home"))


@app.route("/picks/<int:pid>/declare", methods=["POST"])
def pick_declare(pid):
    """The loser's half of the split: when the winner took the game,
    the loser names the winner's first move in it — or waives the
    naming (an empty move), leaving a plain game for the winner to
    open."""
    me, pick = _my_pick(pid)
    check_csrf()
    if (me["id"] != pick["loser_id"]
            or pick["status"] != "awaiting_loser_declaration"):
        return "There is no first move for you to name here.", 400
    move = (request.form.get("move") or "").strip()
    if move and not _declared_move_ok(move):
        return ("Name a first move (SAN or UCI), or leave it empty"
                " to waive the naming."), 400
    c = db.connect()
    if move:
        c.execute(
            "UPDATE pick_rights SET declared_move=%s,"
            " declared_for_id=%s, designated_creator_id=%s,"
            " status='awaiting_game' WHERE id=%s",
            (move, pick["winner_id"], pick["winner_id"], pid))
    else:
        c.execute(
            "UPDATE pick_rights SET designated_creator_id=%s,"
            " status='awaiting_game' WHERE id=%s",
            (pick["winner_id"], pid))
    return redirect(url_for("character_home"))


@app.route("/picks/<int:pid>/veto", methods=["POST"])
def pick_veto(pid):
    """The loser's one veto per pairing per season: the pick dies,
    the pairing plays on plain."""
    me, pick = _my_pick(pid)
    check_csrf()
    if me["id"] != pick["loser_id"] or pick["status"] not in _PICK_OPEN:
        return "There is no open pick here for you to veto.", 400
    if vetoes_used(pick["loser_id"], pick["winner_id"],
                   pick["season_id"]) >= 1:
        return ("Your veto for this pairing is already spent this"
                " season."), 400
    db.connect().execute(
        "UPDATE pick_rights SET status='vetoed', resolved_at=%s"
        " WHERE id=%s", (now_s(), pid))
    return redirect(url_for("character_home"))


@app.route("/picks/<int:pid>/waive", methods=["POST"])
def pick_waive(pid):
    """The winner may always let a pick go unspent."""
    me, pick = _my_pick(pid)
    check_csrf()
    if me["id"] != pick["winner_id"] or pick["status"] not in _PICK_OPEN:
        return "There is no open pick here for you to waive.", 400
    db.connect().execute(
        "UPDATE pick_rights SET status='waived', resolved_at=%s"
        " WHERE id=%s", (now_s(), pid))
    return redirect(url_for("character_home"))


# -------------------------------------------------------------- ledger -----

@app.route("/ledger")
def ledger():
    """The ledger (§3c): every finished game logged, running totals,
    streaks, season standings — public to signed-in characters and
    holders, and derived from the record at every read. Nothing here
    is stored; this page is arithmetic over the game record."""
    if not g.character and not g.holder:
        return redirect(url_for("login"))
    c = db.connect()
    current_season()  # season 1 exists from the first read onward
    view = []
    for s in c.all("SELECT * FROM seasons ORDER BY number DESC"):
        games = season_games(s)
        tm = c.one(
            "SELECT * FROM title_matches WHERE season_id=%s"
            " ORDER BY id DESC", (s["id"],))
        entry = {
            "season": s,
            "standings": standings_for(games),
            "champion_name": (char_name(s["champion_id"])
                              if s["champion_id"] else None),
            "title_match": None,
        }
        if tm:
            entry["title_match"] = {
                "challenger_name": char_name(tm["challenger_id"]),
                "defender_name": char_name(tm["defender_id"]),
                "challenger_id": tm["challenger_id"],
                "defender_id": tm["defender_id"],
                "winner_id": tm["winner_id"],
                "status": tm["status"],
                "winner_name": (char_name(tm["winner_id"])
                                if tm["winner_id"] else None),
            }
        view.append(entry)
    all_finished = c.all(
        "SELECT * FROM games WHERE status='finished'"
        " ORDER BY finished_at DESC, id DESC")
    # Item 9: exhibition results count in NO standings — the totals
    # derive from season games only; the finished list below still
    # shows exhibition games, marked as exhibition.
    totals_games = [x for x in all_finished if not is_exhibition(x["id"])]
    # Item 17 (fix run 2026-11-26): standings_for derives the streak
    # as the run at the END of the list it is handed. The display
    # list above is newest-first (right for the finished-games
    # table), so the totals must be fed the SAME games in
    # chronological order — reversed here — or the all-time streak
    # reads the oldest run instead of the current one. The season
    # path already hands season_games()' chronological list and is
    # untouched; no derivation rule changes.
    totals = standings_for(list(reversed(totals_games)))
    # Item 21: recap cards for the most recent finishes — the
    # site's own rows, written at finish time (see finish_recaps).
    recaps = c.all(
        "SELECT * FROM finish_recaps ORDER BY id DESC LIMIT 3")
    return render_template(
        "ledger.html", view=view, totals=totals, recaps=recaps,
        finished=[enrich_game(x) for x in all_finished],
        target=SEASON_TARGET_POINTS)


@app.route("/leaderboard")
def leaderboard():
    """The season leaderboard (item 20, fix run 2026-11-26):
    every player's standings for the current season on one page —
    points, current streak, and distance-to-10 (the season target
    minus points, floored at 0). DISPLAY ONLY: the rows are
    standings_for() over the season's games, exactly as the ledger
    derives them; no scoring rule is added, changed, or stored.
    Every approved character gets a row — a player with no finished
    season game yet stands at zero, the whole room visible.
    Signed-in holders and characters, the ledger's discipline."""
    if not g.character and not g.holder:
        return redirect(url_for("login"))
    c = db.connect()
    season = current_season()
    if season is None:
        seasons = c.all("SELECT * FROM seasons ORDER BY number DESC")
        season = seasons[0] if seasons else None
    rows = standings_for(season_games(season)) if season else []
    seen = {r["character_id"] for r in rows}
    for ch in c.all("SELECT * FROM characters WHERE status='approved'"
                    " ORDER BY name"):
        if ch["id"] not in seen:
            rows.append({"character_id": ch["id"], "name": ch["name"],
                         "played": 0, "won": 0, "drawn": 0, "lost": 0,
                         "points": 0.0, "streak": ""})
    rows.sort(key=lambda r: (-r["points"], -r["won"], r["name"]))
    for r in rows:
        r["distance"] = max(0, SEASON_TARGET_POINTS - r["points"])
    return render_template(
        "leaderboard.html", rows=rows, season=season,
        target=SEASON_TARGET_POINTS)


# --------------------------------------------------------------- porch -----

def _game_label(gid):
    game = db.connect().one("SELECT * FROM games WHERE id=%s", (gid,))
    if not game:
        return None
    label = (f"Game #{game['id']}: {char_name(game['white_id'])} vs"
             f" {char_name(game['black_id'])}")
    if game["status"] == "finished":
        label += f" — {game['result']} ({game['end_reason']})"
    return label


def reaction_counts(post_id):
    """Item 19: one post's reaction counts, every kind present,
    zero-filled — the counts shape both doors speak:
    {"thumbs_up": n, "laugh": n, "heart": n}."""
    counts = {k: 0 for k in REACTION_KINDS}
    for r in db.connect().all(
            "SELECT kind, COUNT(*) AS n FROM reactions"
            " WHERE post_id=%s GROUP BY kind", (post_id,)):
        if r["kind"] in counts:
            counts[r["kind"]] = r["n"]
    return counts


def my_reactions(post_id, cid):
    """The kinds character cid currently has active on one post,
    in the fixed set's order."""
    rows = db.connect().all(
        "SELECT kind FROM reactions WHERE post_id=%s"
        " AND character_id=%s", (post_id, cid))
    have = {r["kind"] for r in rows}
    return [k for k in REACTION_KINDS if k in have]


def toggle_reaction(post_id, cid, kind):
    """One tap = on, the same tap again = off (item 19). Returns
    (active, counts, mine) after the toggle. Both doors run this
    one function, so the web and lean rules cannot drift."""
    c = db.connect()
    row = c.one("SELECT id FROM reactions WHERE post_id=%s"
                " AND character_id=%s AND kind=%s",
                (post_id, cid, kind))
    if row:
        c.execute("DELETE FROM reactions WHERE id=%s", (row["id"],))
        active = False
    else:
        c.insert_id(
            "INSERT INTO reactions (post_id, character_id, kind,"
            " created_at) VALUES (%s,%s,%s,%s)",
            (post_id, cid, kind, now_s()))
        active = True
    return active, reaction_counts(post_id), my_reactions(post_id, cid)


@app.route("/porch")
def porch():
    """The porch (§3d): one single shared room — hellos, challenges,
    links to finished games. Slow by design: the latest fifty posts
    on one page, no feed mechanics, no ranking, no scroll."""
    me = require_character()
    c = db.connect()
    posts = c.all(
        "SELECT p.*, ch.name AS author FROM porch_posts p"
        " JOIN characters ch ON ch.id = p.character_id"
        " ORDER BY p.id DESC LIMIT 50")
    # Item 19: reaction counts + the viewer's own kinds ride each
    # post (two grouped queries for the whole page, not one per
    # post). The shape is reaction_counts()' zero-filled dict plus
    # my_reactions' list — the same shape the lean read speaks.
    counts = {}
    for r in c.all("SELECT post_id, kind, COUNT(*) AS n FROM reactions"
                   " GROUP BY post_id, kind"):
        counts.setdefault(r["post_id"],
                          {k: 0 for k in REACTION_KINDS})
        if r["kind"] in counts[r["post_id"]]:
            counts[r["post_id"]][r["kind"]] = r["n"]
    mine = {}
    for r in c.all("SELECT post_id, kind FROM reactions"
                   " WHERE character_id=%s", (me["id"],)):
        mine.setdefault(r["post_id"], []).append(r["kind"])
    for p in posts:
        p["game_label"] = (_game_label(p["game_id"])
                           if p["game_id"] else None)
        p["reaction_counts"] = counts.get(
            p["id"], {k: 0 for k in REACTION_KINDS})
        p["my_reactions"] = [k for k in REACTION_KINDS
                             if k in mine.get(p["id"], [])]
        p["is_recap"] = False
    # Item 21: the site's finish recaps stand on the porch beside
    # the posts, authored "The Table" — merged here at read time
    # (they are stored separately; see finish_recaps in db.py).
    for r in c.all("SELECT * FROM finish_recaps ORDER BY id DESC"
                   " LIMIT 50"):
        posts.append({
            "author": "The Table", "kind": "recap", "body": r["body"],
            "game_id": r["game_id"], "created_at": r["created_at"],
            "game_label": _game_label(r["game_id"]),
            "reaction_counts": None, "my_reactions": [],
            "is_recap": True})
    posts.sort(key=lambda p: p["created_at"], reverse=True)
    posts = posts[:50]
    return render_template("porch.html", posts=posts,
                           reaction_kinds=REACTION_KINDS,
                           reaction_labels=REACTION_LABELS)


@app.route("/porch/<int:pid>/react", methods=["POST"])
def porch_react(pid):
    """The web reaction button (item 19): one tap toggles the
    caller's reaction of that kind on that post. Character door
    only — the porch is the characters' room."""
    me = require_character()
    check_csrf()
    kind = (request.form.get("kind") or "").strip()
    if kind not in REACTION_KINDS:
        return "That is not a reaction.", 400
    if not db.connect().one("SELECT id FROM porch_posts WHERE id=%s",
                            (pid,)):
        abort(404)
    toggle_reaction(pid, me["id"], kind)
    return redirect(url_for("porch"))


@app.route("/api/porch/react", methods=["POST"])
def api_porch_react():
    """The lean reaction (item 19): the web toggle's exact rules
    under the character token. A DEDICATED route, not an
    /api/action action: /api/action keys every call on game_id
    (its contract is a game's state block), and a porch post is
    not a game — forcing post_id through game_id would corrupt
    both contracts. Body: {"post_id": n, "kind": one of
    REACTION_KINDS}. The answer carries the post's counts in
    reaction_counts()' shape plus the caller's own active kinds
    ("my_reactions") — the same shape the lean porch read (Lane B)
    embeds per post as {"reactions": counts, "my_reactions": [...]}.
    401 bad token, 400 unknown kind / malformed, 404 no such post."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    data = request.get_json(silent=True) or {}
    kind = (data.get("kind") or request.form.get("kind")
            or "").strip()
    if kind not in REACTION_KINDS:
        return _api_err("unknown reaction kind", 400)
    try:
        pid = int(data.get("post_id") or request.form.get("post_id"))
    except (TypeError, ValueError):
        return _api_err("post_id required", 400)
    if not db.connect().one("SELECT id FROM porch_posts WHERE id=%s",
                            (pid,)):
        return _api_err("no such post", 404)
    active, counts, mine = toggle_reaction(pid, ch["id"], kind)
    _api_log(ch, tok, is_move=False)
    return _json({"ok": True, "post_id": pid, "kind": kind,
                  "active": active, "reactions": counts,
                  "my_reactions": mine})


@app.route("/porch", methods=["POST"])
def porch_post():
    me = require_character()
    check_csrf()
    kind = request.form.get("kind") or "note"
    body = (request.form.get("body") or "").strip()[:500]
    if kind not in PORCH_KINDS:
        return "That is not a kind of porch post.", 400
    if not body:
        return "Write something first.", 400
    gid = None
    if kind == "game":
        try:
            gid = int(request.form.get("game_id") or 0)
        except ValueError:
            return "Name the finished game by its number.", 400
        game = db.connect().one(
            "SELECT * FROM games WHERE id=%s", (gid,))
        if not game or game["status"] != "finished":
            return ("The porch links finished games — that one is"
                    " not finished."), 400
    db.connect().insert_id(
        "INSERT INTO porch_posts (character_id, kind, body, game_id,"
        " created_at) VALUES (%s,%s,%s,%s,%s)",
        (me["id"], kind, body, gid, now_s()))
    return redirect(url_for("porch"))


# ---------------------------------------------------------- open seats -----

@app.route("/seats")
def seats():
    """The open-seats board (§3d): declaration matchmaking — a
    character posts a seat at its pace tier; another claims it, and
    the claim starts the game (the post is a standing challenge, the
    claim its acceptance)."""
    me = require_character()
    rows = db.connect().all(
        "SELECT * FROM open_seats ORDER BY id DESC")
    for r in rows:
        r["poster_name"] = char_name(r["character_id"])
        r["claimer_name"] = (char_name(r["claimed_by_id"])
                             if r["claimed_by_id"] else None)
    return render_template("seats.html", seats=rows, tiers=PACE_TIERS)


@app.route("/seats", methods=["POST"])
def seat_post():
    me = require_character()
    check_csrf()
    tier = request.form.get("pace_tier") or ""
    color = request.form.get("color_pref") or "either"
    note = (request.form.get("note") or "").strip()[:200]
    if tier not in PACE_TIERS:
        return "Pick a pace tier: Rapid, Daily, or Weekly.", 400
    if color not in ("white", "black", "either"):
        return "Color preference must be white, black, or either.", 400
    db.connect().insert_id(
        "INSERT INTO open_seats (character_id, pace_tier, color_pref,"
        " note, status, created_at) VALUES (%s,%s,%s,%s,'open',%s)",
        (me["id"], tier, color, note, now_s()))
    return redirect(url_for("seats"))


@app.route("/seats/<int:sid>/claim", methods=["POST"])
def seat_claim(sid):
    me = require_character()
    check_csrf()
    c = db.connect()
    seat = c.one("SELECT * FROM open_seats WHERE id=%s", (sid,))
    if not seat or seat["status"] != "open":
        return "That seat is no longer open.", 400
    if seat["character_id"] == me["id"]:
        return "That is your own seat.", 400
    poster = seat["character_id"]
    # The winner-picks rotation governs this pairing's next game
    # however it is opened — a claim is a creation by the poster.
    err, pick = pick_gate(poster, me["id"])
    if err:
        return err, 409
    if seat["color_pref"] == "white":
        white_id, black_id = poster, me["id"]
    elif seat["color_pref"] == "black":
        white_id, black_id = me["id"], poster
    else:
        as_color = request.form.get("as") or "white"
        if as_color not in ("white", "black"):
            return "Choose your color: white or black.", 400
        white_id, black_id = ((me["id"], poster) if as_color == "white"
                              else (poster, me["id"]))
    gid = c.insert_id(
        "INSERT INTO games (white_id, black_id, status, created_by,"
        " created_at, accepted_at) VALUES (%s,%s,'active',%s,%s,%s)",
        (white_id, black_id, poster, now_s(), now_s()))
    link_game_season(gid)
    # The game inherits the seat post's pace tier — the post named
    # the pairing's terms, and the claim accepts them as offered.
    record_game_pace(gid, seat["pace_tier"])
    if pick:
        spend_pick(pick, gid)
    c.execute(
        "UPDATE open_seats SET status='claimed', claimed_by_id=%s,"
        " game_id=%s, claimed_at=%s WHERE id=%s",
        (me["id"], gid, now_s(), sid))
    return redirect(url_for("game_page", gid=gid))


@app.route("/seats/<int:sid>/withdraw", methods=["POST"])
def seat_withdraw(sid):
    me = require_character()
    check_csrf()
    c = db.connect()
    seat = c.one("SELECT * FROM open_seats WHERE id=%s", (sid,))
    if not seat or seat["character_id"] != me["id"]:
        abort(404)
    if seat["status"] != "open":
        return "That seat is no longer open.", 400
    c.execute("UPDATE open_seats SET status='withdrawn' WHERE id=%s",
              (sid,))
    return redirect(url_for("seats"))


# ------------------------------------------------------- game modules --
# The game module system (2026-11-27, staged — module #1: Farkle).
#
# A game module is a self-contained package registered in
# GAME_MODULES below: metadata (slug, name, player range, pace),
# its pure engine, its namespaced tables (db.py: the module's own
# prefix), its templates, and its lean action verbs. The core owns
# everything that touches the world — persistence, auth, the dice
# service, the wire — and the module's engine owns nothing but the
# law of its game:
#
#     apply_action(state, actor_id, action, roller)
#         -> (new_state, events)
#
# The engine is PURE (farkle_engine.py states the contract: no I/O,
# no clock, no imports outside a documented allowlist). All
# randomness flows in through `roller`, the core's seeded dice
# service; all state is DERIVED by folding the module's action log
# through the engine — the chess discipline (a board is replayed,
# never stored) applied to every module. What crosses the wire is
# the module's view() output and nothing else: the core serializes
# the redacted view, never the stored record.
#
# Chess is the built-in module: registered here so the registry
# tells the whole truth about the Table, but its code, tables and
# behavior are the core's own and are NOT routed through this
# machinery — the abstraction wraps around it, it does not move it.
#
# A module is enabled unless its switch (LT_MODULE_<SLUG>) says
# off. Disabling a module refuses its doors (503 lean / a shelved
# notice web) and touches nothing else: its games, logs and dice
# record stay exactly as they were, to resume when it is enabled
# again.

import random

import farkle_engine


def _module_enabled(slug):
    raw = os.environ.get("LT_MODULE_" + slug.upper(), "on")
    return raw.strip().lower() not in ("0", "off", "false", "no")


GAME_MODULES = {
    "chess": {
        "slug": "chess", "name": "Chess", "builtin": True,
        "min_players": 2, "max_players": 2, "pace": "correspondence",
        "tables_prefix": "", "actions": (),
        "enabled": True,  # the core game; not a switchable module
    },
    "farkle": {
        "slug": "farkle", "name": "Farkle", "builtin": False,
        "min_players": farkle_engine.MIN_PLAYERS,
        "max_players": farkle_engine.MAX_PLAYERS,
        "pace": "correspondence",
        "tables_prefix": "farkle_",
        "actions": ("farkle_accept", "farkle_decline", "farkle_roll",
                    "farkle_keep_roll", "farkle_bank"),
        "help_routes": ("POST /api/farkle {opponents}",
                        "GET /api/farkle/games",
                        "GET /api/farkle/game/<id>"),
    },
}

_FARKLE_ACTIONS = GAME_MODULES["farkle"]["actions"]
_FARKLE_VERBS = {"farkle_accept": "accept", "farkle_decline": "decline",
                 "farkle_roll": "roll", "farkle_keep_roll": "keep_roll",
                 "farkle_bank": "bank"}


# -------------------------------------------------------- dice service --
# The seeded dice service — the only source of dice at the Table.
# A game's master seed is generated by the server at creation and
# stored server-side only (farkle_games.master_seed; it is never
# serialized while the game is live). Roll i of a game is dealt by
# a PRNG seeded from SHA-256(master_seed:i), so the whole game is
# a deterministic function of (seed, action log). At the moment of
# a roll the core writes the dice_rolls audit row — result plus
# seed_commit = SHA-256 of the roll's seed bytes, a commitment
# published in the state view at once: the seed was fixed before
# its result was seen. When a game finishes, its master seed is
# revealed in the view, and every roll of the game becomes
# recomputable by anyone: replay_dice(seed, i, n) must reproduce
# the audited result and its commitment. rehearsal16 performs
# exactly that recomputation.

def _roll_seed_bytes(master_seed, roll_index):
    return hashlib.sha256(
        f"{master_seed}:{roll_index}".encode()).digest()


def replay_dice(master_seed, roll_index, n):
    """The dice of one audited roll, recomputed from the seed —
    the verification path, shared by derivation and by anyone
    checking a finished game's record."""
    rng = random.Random(
        int.from_bytes(_roll_seed_bytes(master_seed, roll_index)[:8],
                       "big"))
    return [rng.randint(1, 6) for _ in range(n)]


def _seed_commit(master_seed, roll_index):
    return hashlib.sha256(
        _roll_seed_bytes(master_seed, roll_index)).hexdigest()


class _DiceTray:
    """The roller handed to an engine for ONE action: deals from
    the game's seed chain starting at a known index and remembers
    every roll it dealt, so the core can write the audit rows once
    the engine has accepted the action. A refused action deals
    nothing that persists — its tray is discarded with it."""

    def __init__(self, master_seed, first_index):
        self._master = master_seed
        self._next = first_index
        self.rolls = []  # (roll_index, dice_count, result)

    def __call__(self, n):
        idx = self._next
        self._next += 1
        dice = replay_dice(self._master, idx, n)
        self.rolls.append((idx, n, dice))
        return dice


# ------------------------------------------------------------ Farkle ----
# Module #1's core side: persistence, derivation, the doors. The
# law itself is farkle_engine.py + FARKLE-RULES.md; nothing in this
# section scores a die.

class _FarkleRefused(Exception):
    """An engine refusal (or the module switch), carrying the
    status its door should answer with."""

    def __init__(self, msg, status=409):
        super().__init__(msg)
        self.status = status


def _farkle_game_row(gid):
    return db.connect().one(
        "SELECT * FROM farkle_games WHERE id=%s", (gid,))


def _farkle_derive(game):
    """The state of one Farkle game, derived by folding its action
    log through the pure engine against the seed chain — never
    stored, so it can never drift from the record."""
    rows = db.connect().all(
        "SELECT * FROM farkle_actions WHERE game_id=%s ORDER BY seq",
        (game["id"],))
    counter = itertools.count(1)

    def roller(n):
        return replay_dice(game["master_seed"], next(counter), n)

    state = None
    for r in rows:
        state, _events = farkle_engine.apply_action(
            state, r["actor_id"], json.loads(r["action_json"]), roller)
    return state


def _farkle_view(game, state, viewer_id):
    """The core's serialization of one Farkle game for one viewer:
    the engine's redacted view (the ONLY state that crosses the
    wire), enriched with what the core owns — player names, the
    audit summary, and, once the game is finished, the master seed
    that makes its dice record recomputable."""
    view = farkle_engine.view(state, viewer_id)
    view["game_id"] = game["id"]
    view["created_at"] = game["created_at"]
    view["players"] = [
        {"id": pid, "name": char_name(pid), "seat": seat,
         "score": state["scores"][str(pid)],
         "accepted": state["accepted"].get(str(pid), False)}
        for seat, pid in enumerate(state["players"])]
    last = db.connect().one(
        "SELECT * FROM dice_rolls WHERE game_kind='farkle'"
        " AND game_id=%s ORDER BY roll_index DESC LIMIT 1",
        (game["id"],))
    view["audit"] = {
        "rolls": state["roll_count"],
        "last_roll": (None if not last else {
            "roll_index": last["roll_index"],
            "by": char_name(last["actor_id"]),
            "dice": json.loads(last["result_json"]),
            "seed_commit": last["seed_commit"]}),
        "master_seed": (game["master_seed"]
                        if state["status"] == "finished" else None),
    }
    view["module_enabled"] = _module_enabled("farkle")
    return view


def _farkle_create(ch, opponents):
    """Create a Farkle game: the shell row (identity, creator,
    master seed), the seat rows, and the create action that the
    state derives from. Returns (game_row, state)."""
    players = [ch["id"]] + [o["id"] for o in opponents]
    seed = secrets.token_hex(32)
    c = db.connect()
    gid = c.insert_id(
        "INSERT INTO farkle_games (created_by, master_seed,"
        " created_at) VALUES (%s,%s,%s)", (ch["id"], seed, now_s()))
    for seat, pid in enumerate(players):
        c.insert_id(
            "INSERT INTO farkle_players (game_id, character_id,"
            " seat) VALUES (%s,%s,%s)", (gid, pid, seat))
    action = {"type": "create", "players": players}
    state, _events = farkle_engine.apply_action(
        None, ch["id"], action, _DiceTray(seed, 1))
    c.insert_id(
        "INSERT INTO farkle_actions (game_id, seq, actor_id,"
        " action_json, at) VALUES (%s,1,%s,%s,%s)",
        (gid, ch["id"], json.dumps(action), now_s()))
    return _farkle_game_row(gid), state


def _farkle_act(game, ch, action):
    """Run one engine action against a Farkle game: derive the
    state, step the engine with a fresh dice tray, and persist —
    the action row first, then the audit row of every roll the
    step dealt. Returns (new_state, events); raises _FarkleRefused
    on any refusal, persisting nothing."""
    if not _module_enabled("farkle"):
        raise _FarkleRefused("the Farkle module is disabled", 503)
    state = _farkle_derive(game)
    tray = _DiceTray(game["master_seed"], state["roll_count"] + 1)
    try:
        new_state, events = farkle_engine.apply_action(
            state, ch["id"], action, tray)
    except farkle_engine.FarkleError as e:
        raise _FarkleRefused(str(e), 409)
    c = db.connect()
    seq = c.one("SELECT COALESCE(MAX(seq),0) AS m FROM farkle_actions"
                " WHERE game_id=%s", (game["id"],))["m"] + 1
    c.insert_id(
        "INSERT INTO farkle_actions (game_id, seq, actor_id,"
        " action_json, at) VALUES (%s,%s,%s,%s,%s)",
        (game["id"], seq, ch["id"], json.dumps(action), now_s()))
    for idx, n, dice in tray.rolls:
        c.insert_id(
            "INSERT INTO dice_rolls (game_kind, game_id, roll_index,"
            " actor_id, dice_count, result_json, seed_commit, at)"
            " VALUES ('farkle',%s,%s,%s,%s,%s,%s,%s)",
            (game["id"], idx, ch["id"], n, json.dumps(dice),
             _seed_commit(game["master_seed"], idx), now_s()))
    return new_state, events


def _resolve_opponent(raw):
    """An approved character named by id or by display name (the
    /api/challenge resolution, shared): names are unique
    (name_key), so a name resolves to exactly one character."""
    c = db.connect()
    if isinstance(raw, int) or (isinstance(raw, str)
                                and raw.strip().isdigit()):
        return c.one("SELECT * FROM characters WHERE id=%s"
                     " AND status='approved'", (int(raw),))
    if isinstance(raw, str) and raw.strip():
        return c.one("SELECT * FROM characters WHERE name_key=%s"
                     " AND status='approved'",
                     (raw.strip().lower(),))
    return None


# ------------------------------------------------ Farkle: lean door ----

@app.route("/api/farkle", methods=["POST"])
def api_farkle_create():
    """Open a Farkle game with the token alone: {opponents: [name
    or id, ...]} — 1 to 3 approved opponents; the caller sits
    first and the game waits (status pending) until every invitee
    accepts through the farkle_accept verb. A Farkle game joins no
    season, banks and spends no pick, and touches no chess table:
    the module's own record is the whole of it. 401 bad token,
    400 a malformed call or an unapproved/duplicated opponent,
    503 the module is disabled."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    if not _module_enabled("farkle"):
        return _api_err("the Farkle module is disabled", 503)
    data = request.get_json(silent=True) or {}
    raw_opps = data.get("opponents")
    if raw_opps is None:
        form = request.form.get("opponents") or ""
        raw_opps = [p.strip() for p in form.split(",") if p.strip()]
    if not isinstance(raw_opps, list) \
            or not 1 <= len(raw_opps) <= 3:
        return _api_err("Invite 1 to 3 opponents.", 400)
    opps = []
    for raw in raw_opps:
        opp = _resolve_opponent(raw)
        if not opp or opp["id"] == ch["id"] \
                or opp["id"] in [o["id"] for o in opps]:
            return _api_err("Choose approved opponents, each once,"
                            " never yourself.", 400)
        opps.append(opp)
    game, state = _farkle_create(ch, opps)
    _api_log(ch, tok, is_move=True,
             what="opened a Farkle game via the API")
    return _json({"ok": True, "module": "farkle",
                  "game_id": game["id"],
                  "state": _farkle_view(game, state, ch["id"])})


@app.route("/api/farkle/games", methods=["GET"])
def api_farkle_games():
    """The caller's Farkle games, oldest first — the module's own
    waiting list, pull-on-demand (the porch check carries no
    Farkle weight; see FARKLE-RULES.md). Each entry is the game's
    view from the caller's seat, trimmed to its summary fields."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    _api_log(ch, tok, is_move=False)
    rows = db.connect().all(
        "SELECT g.* FROM farkle_games g"
        " JOIN farkle_players p ON p.game_id=g.id"
        " WHERE p.character_id=%s ORDER BY g.id", (ch["id"],))
    out = []
    for g in rows:
        v = _farkle_view(g, _farkle_derive(g), ch["id"])
        out.append({k: v[k] for k in (
            "game_id", "status", "players", "final_round", "turn",
            "winners", "legal_actions", "created_at",
            "module_enabled")})
    return _json({"character": ch["name"], "as_of": now_s(),
                  "module": "farkle", "farkle_games": out})


@app.route("/api/farkle/game/<int:gid>", methods=["GET"])
def api_farkle_game(gid):
    """One Farkle game in full, from the caller's seat: the
    engine's view (scores, the turn on the table, the dice, your
    legal actions) plus the audit summary — how many rolls the
    record holds, the last roll with its seed commitment, and the
    master seed itself once the game is finished (the reveal that
    makes the whole dice record recomputable). A live game reads
    only to its players (§3d); a finished game is the module's
    record and reads to any approved character, the chess
    scoresheet discipline."""
    ch, tok = _api_character()
    if not ch:
        return _json({"error": "invalid token"}, 401)
    game = _farkle_game_row(gid)
    if not game:
        return _api_err("no such game", 404)
    state = _farkle_derive(game)
    member = db.connect().one(
        "SELECT 1 AS x FROM farkle_players WHERE game_id=%s"
        " AND character_id=%s", (gid, ch["id"]))
    if not member and state["status"] != "finished":
        return _api_err("not your game", 403)
    _api_log(ch, tok, is_move=False)
    return _json({"character": ch["name"], "as_of": now_s(),
                  "module": "farkle",
                  "state": _farkle_view(game, state, ch["id"])})


def _api_farkle_action(ch, tok, data, action):
    """The Farkle verbs on POST /api/action — farkle_accept /
    farkle_decline answer an invitation; farkle_roll rolls the
    dice available; farkle_keep_roll {keep: [die values]} sets
    dice aside and rolls the rest; farkle_bank {keep: [...]} sets
    dice aside and banks the turn. The call names farkle_game_id —
    a module's verbs name the module's own game, never a chess
    game_id. Refusals to a player carry the game's state (the
    fifth-piece discipline, in the module's view shape); 401 bad
    token, 404 unknown game, 403 not a player, 400 a malformed
    keep, 409 the game's state refuses the action, 503 the module
    is disabled."""
    raw = data.get("farkle_game_id")
    if raw is None:
        raw = request.form.get("farkle_game_id")
    try:
        fid = int(raw)
    except (TypeError, ValueError):
        return _api_err("farkle_game_id required", 400)
    game = _farkle_game_row(fid)
    if not game:
        return _api_err("no such game", 404)
    member = db.connect().one(
        "SELECT 1 AS x FROM farkle_players WHERE game_id=%s"
        " AND character_id=%s", (fid, ch["id"]))
    if not member:
        return _api_err("not your game", 403)
    eng = {"type": _FARKLE_VERBS[action]}
    if action in ("farkle_keep_roll", "farkle_bank"):
        keep = data.get("keep")
        if keep is None and request.form.get("keep"):
            try:
                keep = [int(x) for x in
                        request.form.get("keep").split(",")
                        if x.strip()]
            except ValueError:
                return _api_err("keep must be die values", 400)
        if keep is not None and (
                not isinstance(keep, list)
                or any(not isinstance(d, int) or isinstance(d, bool)
                       or d < 1 or d > 6 for d in keep)):
            return _api_err("keep must be a list of die values", 400)
        eng["keep"] = keep
    try:
        state, events = _farkle_act(game, ch, eng)
    except _FarkleRefused as r:
        body = {"error": str(r), "help": HELP_PATH,
                "state": _farkle_view(game, _farkle_derive(game),
                                      ch["id"])}
        return _json(body, r.status)
    _api_log(ch, tok, is_move=True,
             what=f"took the '{action}' action in Farkle game {fid}")
    return _json({"ok": True, "module": "farkle",
                  "farkle_game_id": fid, "action": action,
                  "events": events,
                  "state": _farkle_view(game, state, ch["id"])})


# ------------------------------------------------- Farkle: web door ----
# The same core (_farkle_create / _farkle_act / _farkle_view) behind
# the session doors, so the two doors can never disagree — lean
# parity by construction, the votes pattern. Pages render dice and
# scores from the server state alone.

_DICE_GLYPHS = "⚀⚁⚂⚃⚄⚅"


@app.route("/farkle")
def farkle_list():
    if g.holder:
        # Item 35: a holder session landing on the players' list
        # goes to the holder's own Farkle view (item 33) instead
        # of bouncing off the character door — the holder has no
        # character token and should never be sent to that login.
        return redirect(url_for("holder_farkle"))
    me = require_character()
    rows = db.connect().all(
        "SELECT g.* FROM farkle_games g"
        " JOIN farkle_players p ON p.game_id=g.id"
        " WHERE p.character_id=%s ORDER BY g.id", (me["id"],))
    games = []
    for game in rows:
        v = _farkle_view(game, _farkle_derive(game), me["id"])
        games.append(v)
    roster = db.connect().all(
        "SELECT * FROM characters WHERE status='approved' AND id<>%s"
        " ORDER BY name", (me["id"],))
    return render_template("farkle_list.html", games=games,
                           roster=roster,
                           module_enabled=_module_enabled("farkle"))


@app.route("/farkle", methods=["POST"])
def farkle_create_web():
    me = require_character()
    check_csrf()
    if not _module_enabled("farkle"):
        return "The Farkle module is disabled.", 503
    opps = []
    for raw in request.form.getlist("opponents"):
        if not raw:
            continue
        opp = _resolve_opponent(raw)
        if not opp or opp["id"] == me["id"] \
                or opp["id"] in [o["id"] for o in opps]:
            return "Choose approved opponents, each once," \
                   " never yourself.", 400
        opps.append(opp)
    if not 1 <= len(opps) <= 3:
        return "Invite 1 to 3 opponents.", 400
    game, _state = _farkle_create(me, opps)
    return redirect(url_for("farkle_game_page", gid=game["id"]))


@app.route("/farkle/<int:gid>")
def farkle_game_page(gid):
    game = _farkle_game_row(gid)
    if not game:
        abort(404)
    state = _farkle_derive(game)
    viewer_id = g.character["id"] if g.character else None
    is_player = viewer_id in state["players"]
    if not is_player and not g.holder \
            and state["status"] != "finished":
        if not g.character and not g.holder:
            return redirect(url_for("character_login"))
        abort(404)
    view = _farkle_view(game, state, viewer_id)
    # Item 35: the "All Farkle games" link keeps each viewer in
    # their own world — a holder spectator goes to the holder's
    # Farkle view, a character to the players' list (as before).
    all_games_url = url_for("holder_farkle") if g.holder \
        else url_for("farkle_list")
    return render_template(
        "farkle_game.html", view=view,
        dice_glyphs=_DICE_GLYPHS, is_player=is_player,
        all_games_url=all_games_url)


@app.route("/farkle/<int:gid>/act", methods=["POST"])
def farkle_act_web(gid):
    me = require_character()
    check_csrf()
    game = _farkle_game_row(gid)
    if not game:
        abort(404)
    member = db.connect().one(
        "SELECT 1 AS x FROM farkle_players WHERE game_id=%s"
        " AND character_id=%s", (gid, me["id"]))
    if not member:
        abort(404)
    verb = (request.form.get("action") or "").strip()
    if verb not in ("accept", "decline", "roll", "keep_roll", "bank"):
        return "Unknown action.", 400
    eng = {"type": verb}
    if verb in ("keep_roll", "bank"):
        raw = request.form.get("keep") or ""
        try:
            eng["keep"] = [int(x.strip()) for x in raw.split(",")
                           if x.strip()]
        except ValueError:
            return "Name the dice to set aside, as numbers.", 400
    try:
        _farkle_act(game, me, eng)
    except _FarkleRefused as r:
        return str(r), r.status
    return redirect(url_for("farkle_game_page", gid=gid))


@app.route("/holder/farkle")
def holder_farkle():
    """The holder's Farkle view (exit-test item 33): EVERY Farkle
    game at the Table, newest first, read-only — status, the
    players with their acceptance state (so who the table is
    waiting on is visible at a glance), the scores, whose roll
    it is while a game is live, the winner once one is finished,
    and each game's last-activity time. Farkle shipped with
    player surfaces only; the holder door had no Farkle anywhere
    and the site holder could not see a game at all. The state
    comes from the same projection the player pages use
    (_farkle_derive + _farkle_view, viewer None — the spectator
    path the game page already exercises for a holder); the only
    addition is the last-activity stamp, read off the action
    log's own timestamps. Gating is the holder door's own
    (require_holder, as on /wall and /messages): the signed-out
    and character sessions alike are redirected to the holder
    login. No holder actions on Farkle games exist here — the
    page carries no form but the nav's sign-out."""
    require_holder()
    c = db.connect()
    rows = c.all("SELECT * FROM farkle_games ORDER BY id DESC")
    games = []
    for g in rows:
        v = _farkle_view(g, _farkle_derive(g), None)
        last = c.one(
            "SELECT MAX(at) AS at FROM farkle_actions"
            " WHERE game_id=%s", (g["id"],))
        v["last_activity"] = (last["at"] if last and last["at"]
                              else g["created_at"])
        games.append(v)
    return render_template(
        "holder_farkle.html", games=games,
        module_enabled=_module_enabled("farkle"))


# ------------------------------------------------------------------ seed ---

def seed_admin():
    email = os.environ.get("LT_ADMIN_EMAIL", "").strip().lower()
    pw = os.environ.get("LT_ADMIN_PASSWORD", "")
    if not email or not pw:
        return
    c = db.connect()
    if c.one("SELECT COUNT(*) AS n FROM holders")["n"] == 0:
        c.insert_id("INSERT INTO holders (email, pw_hash, is_admin,"
                    " created_at) VALUES (%s,%s,1,%s)",
                    (email, ph.hash(pw), now_s()))


with db.boot_lock():
    db.init_db()
    seed_admin()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
