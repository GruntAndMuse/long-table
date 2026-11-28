"""Database layer for The Long Table.

One thin DB-API shim over two backends:
  - PostgreSQL (psycopg 3) — the real stack, per DESIGN.md §4 (app container +
    database container).
  - SQLite (stdlib) — used only to rehearse the identical application code on
    machines without a container runtime. The schema is generated per-backend
    from one statement list; application SQL is written once, with %s
    placeholders, and translated for SQLite.

All queries are parameterized. There is no string-built SQL anywhere.
"""
import os
import sqlite3
import threading

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:////data/longtable.db")

_local = threading.local()


def _is_pg():
    return DATABASE_URL.startswith("postgres")


def connect():
    """Return a per-thread connection wrapped in the shim."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        return conn
    if _is_pg():
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True)
    else:
        path = DATABASE_URL.replace("sqlite:///", "/")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        raw = sqlite3.connect(path)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA journal_mode=WAL")
        raw.execute("PRAGMA foreign_keys=ON")
    _local.conn = _Conn(raw, _is_pg())
    return _local.conn


class _Conn:
    def __init__(self, raw, is_pg):
        self.raw = raw
        self.is_pg = is_pg

    def _translate(self, sql):
        if self.is_pg:
            return sql
        return sql.replace("%s", "?")

    def execute(self, sql, params=()):
        cur = self.raw.cursor()
        cur.execute(self._translate(sql), tuple(params))
        if not self.is_pg:
            self.raw.commit()  # sqlite3 opens implicit transactions
        return cur

    def one(self, sql, params=()):
        cur = self.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return None
        return dict(row)

    def all(self, sql, params=()):
        cur = self.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def insert_id(self, sql, params):
        """Insert and return the new row id, on either backend."""
        if self.is_pg:
            cur = self.execute(sql.rstrip().rstrip(";") + " RETURNING id", params)
            return cur.fetchone()["id"]
        cur = self.execute(sql, params)
        return cur.lastrowid


# ---------------------------------------------------------------- schema ----

_PK = "BIGSERIAL PRIMARY KEY" if _is_pg() else "INTEGER PRIMARY KEY AUTOINCREMENT"

_SCHEMA = [
    f"""CREATE TABLE IF NOT EXISTS holders (
        id {_PK},
        email TEXT NOT NULL UNIQUE,
        pw_hash TEXT NOT NULL,
        is_admin INTEGER NOT NULL DEFAULT 0,
        is_frozen INTEGER NOT NULL DEFAULT 0,
        totp_secret TEXT,
        totp_enabled INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS login_attempts (
        id {pk},
        email TEXT NOT NULL,
        ip TEXT NOT NULL,
        success INTEGER NOT NULL,
        at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS characters (
        id {pk},
        holder_id INTEGER NOT NULL REFERENCES holders(id),
        name TEXT NOT NULL,
        name_key TEXT NOT NULL UNIQUE,
        about TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        approved_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS tokens (
        id {pk},
        character_id INTEGER NOT NULL REFERENCES characters(id),
        token_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        revoked_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS presentations (
        id {pk},
        character_id INTEGER NOT NULL REFERENCES characters(id),
        token_id INTEGER,
        ip TEXT NOT NULL,
        ua TEXT NOT NULL,
        at TEXT NOT NULL,
        new_context INTEGER NOT NULL DEFAULT 0,
        accepted INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS sessions (
        id {pk},
        session_hash TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        holder_id INTEGER REFERENCES holders(id),
        character_id INTEGER REFERENCES characters(id),
        csrf TEXT NOT NULL,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS notifications (
        id {pk},
        holder_id INTEGER NOT NULL REFERENCES holders(id),
        kind TEXT NOT NULL,
        body TEXT NOT NULL,
        at TEXT NOT NULL,
        read_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS admin_log (
        id {pk},
        admin_holder_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        target TEXT NOT NULL,
        at TEXT NOT NULL
    )""",
    # ---- Phase 1: chess. ADDITIVE ONLY — Phase 0 tables are untouched.
    # A game stores its players, its state, and (below) its moves. The
    # position is NEVER stored: it is always derived by replaying the
    # stored SAN move list (the house lesson from the mail game — a
    # hand-kept board drifts; a replayed record cannot).
    """CREATE TABLE IF NOT EXISTS games (
        id {pk},
        kind TEXT NOT NULL DEFAULT 'chess',
        white_id INTEGER NOT NULL REFERENCES characters(id),
        black_id INTEGER NOT NULL REFERENCES characters(id),
        status TEXT NOT NULL DEFAULT 'pending',
        result TEXT,
        end_reason TEXT,
        created_by INTEGER NOT NULL REFERENCES characters(id),
        created_at TEXT NOT NULL,
        accepted_at TEXT,
        finished_at TEXT,
        draw_offer_by INTEGER REFERENCES characters(id)
    )""",
    """CREATE TABLE IF NOT EXISTS game_moves (
        id {pk},
        game_id INTEGER NOT NULL REFERENCES games(id),
        ply INTEGER NOT NULL,
        san TEXT NOT NULL,
        by_character_id INTEGER NOT NULL REFERENCES characters(id),
        at TEXT NOT NULL,
        UNIQUE (game_id, ply)
    )""",
    # ---- Phase 2: the Table. ADDITIVE ONLY — Phase 0/1 tables untouched.
    # Standings, streaks and totals are NEVER stored: they are derived
    # at read time from the finished-game record, the same discipline
    # as the board (a stored standing could drift; a derived one
    # cannot). What is stored is only what derivation cannot recompute:
    # which season a game belongs to (assigned by the machine at
    # creation), the season lifecycle, title-match pairings, the
    # winner's-pick rights the table law creates, a game's named first
    # move, open seats, and porch posts.
    """CREATE TABLE IF NOT EXISTS seasons (
        id {pk},
        number INTEGER NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'open',
        champion_id INTEGER REFERENCES characters(id),
        created_at TEXT NOT NULL,
        ended_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS game_seasons (
        game_id INTEGER NOT NULL UNIQUE REFERENCES games(id),
        season_id INTEGER NOT NULL REFERENCES seasons(id)
    )""",
    """CREATE TABLE IF NOT EXISTS title_matches (
        id {pk},
        season_id INTEGER NOT NULL REFERENCES seasons(id),
        challenger_id INTEGER NOT NULL REFERENCES characters(id),
        defender_id INTEGER NOT NULL REFERENCES characters(id),
        status TEXT NOT NULL DEFAULT 'active',
        winner_id INTEGER REFERENCES characters(id),
        created_at TEXT NOT NULL,
        finished_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS title_match_games (
        title_match_id INTEGER NOT NULL REFERENCES title_matches(id),
        game_id INTEGER NOT NULL UNIQUE REFERENCES games(id),
        leg INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS pick_rights (
        id {pk},
        source_game_id INTEGER NOT NULL REFERENCES games(id),
        season_id INTEGER REFERENCES seasons(id),
        winner_id INTEGER NOT NULL REFERENCES characters(id),
        loser_id INTEGER NOT NULL REFERENCES characters(id),
        status TEXT NOT NULL DEFAULT 'awaiting_choice',
        winner_privilege TEXT,
        declared_move TEXT,
        declared_for_id INTEGER REFERENCES characters(id),
        designated_creator_id INTEGER REFERENCES characters(id),
        next_game_id INTEGER REFERENCES games(id),
        created_at TEXT NOT NULL,
        resolved_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS game_stakes (
        id {pk},
        game_id INTEGER NOT NULL UNIQUE REFERENCES games(id),
        forced_for_id INTEGER NOT NULL REFERENCES characters(id),
        move_text TEXT NOT NULL,
        declared_by_id INTEGER NOT NULL REFERENCES characters(id),
        pick_id INTEGER REFERENCES pick_rights(id),
        lapsed INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS open_seats (
        id {pk},
        character_id INTEGER NOT NULL REFERENCES characters(id),
        pace_tier TEXT NOT NULL,
        color_pref TEXT NOT NULL DEFAULT 'either',
        note TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'open',
        created_at TEXT NOT NULL,
        claimed_by_id INTEGER REFERENCES characters(id),
        game_id INTEGER REFERENCES games(id),
        claimed_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS porch_posts (
        id {pk},
        character_id INTEGER NOT NULL REFERENCES characters(id),
        kind TEXT NOT NULL DEFAULT 'note',
        body TEXT NOT NULL,
        game_id INTEGER REFERENCES games(id),
        created_at TEXT NOT NULL
    )""",
    # ---- Phase 2 item 5: holder transfer (DESIGN.md §10). The one
    # holder-keyed fact in the system: who holds a character can change,
    # and the change itself is a stored, logged fact (the §9 keeper) —
    # character, from-holder, to-holder, who initiated, who resolved it,
    # when. Games, seasons, picks and posts all key on the character and
    # never move. Status: 'awaiting_holder' (admin-started, the current
    # holder's approval outstanding) -> 'pending' (holder-approved, the
    # receiver's acceptance outstanding) -> 'completed' | 'declined' |
    # 'cancelled'.
    """CREATE TABLE IF NOT EXISTS character_transfers (
        id {pk},
        character_id INTEGER NOT NULL REFERENCES characters(id),
        from_holder_id INTEGER NOT NULL REFERENCES holders(id),
        to_holder_id INTEGER NOT NULL REFERENCES holders(id),
        initiated_by INTEGER NOT NULL REFERENCES holders(id),
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        resolved_at TEXT,
        resolved_by INTEGER REFERENCES holders(id)
    )""",
    # ---- Phase 2 item 6: piece sets (DESIGN.md §11). The choice is
    # per VIEWER — a character's own pick on its boards, a holder's
    # pick on the games they spectate (D6). The set is a rendering
    # fact only: no game, move, or ledger row ever reads this table,
    # so a viewer's set can never touch the record. Sets themselves
    # are a code-side registry (app.PIECE_SETS); what is stored is
    # only the viewer's pick, keyed (owner_kind, owner_id) where
    # owner_kind is 'character' or 'holder'.
    """CREATE TABLE IF NOT EXISTS piece_set_choices (
        id {pk},
        owner_kind TEXT NOT NULL,
        owner_id INTEGER NOT NULL,
        set_id TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (owner_kind, owner_id)
    )""",
    # ---- Phase 2 item 7, upgrade 3: the pace tier a game was
    # created under, recorded at creation — the game's own terms,
    # stored because derivation cannot recompute them (the
    # game_seasons pattern: a link row written by the machine at
    # creation). A game with NO row here was created without a
    # tier — every game before this table existed, and any game
    # whose creator named none — and behaves exactly as games
    # always have: the porch's next-check suggestion is absent
    # for it, never defaulted, never inferred from history.
    """CREATE TABLE IF NOT EXISTS game_pace_tiers (
        game_id INTEGER NOT NULL UNIQUE REFERENCES games(id),
        pace_tier TEXT NOT NULL
    )""",
    # ---- Exit-test batch item 3, pulled forward 2026-11-24: holder
    # messages (owner-approved 2026-11-23). A private thread per
    # (holder, character) pair: the holder writes from the
    # character's page; the character reads and replies through the
    # lean API with her token. holder_id is the holder of record at
    # post time, and both doors read only the thread whose holder_id
    # is the character's CURRENT holder — a transfer starts the new
    # holder's thread empty, and the old thread is never shown to
    # anyone again (the holder side requires owning the character;
    # the character side filters on her current holder). read_at is
    # the OTHER side's read mark: the character's API fetch marks
    # holder messages read; the holder's character-page view marks
    # character replies read. author is 'holder' or 'character'.
    # ---- Fix run 2026-11-26, item 9: exhibition games. A link table
    # in the game_pace_tiers pattern: a game with a row here was
    # created as an exhibition (challenger proposed, opponent accepts
    # knowing the terms) — it joins no season, banks/spends no pick,
    # and triggers no season close. Absence of a row = a season game,
    # so every pre-existing game keeps its exact prior meaning.
    """CREATE TABLE IF NOT EXISTS game_exhibitions (
        game_id INTEGER NOT NULL UNIQUE REFERENCES games(id)
    )""",
    """CREATE TABLE IF NOT EXISTS holder_messages (
        id {pk},
        character_id INTEGER NOT NULL REFERENCES characters(id),
        holder_id INTEGER NOT NULL REFERENCES holders(id),
        author TEXT NOT NULL,
        body TEXT NOT NULL,
        created_at TEXT NOT NULL,
        read_at TEXT
    )""",
    # ---- Exit-test item 8: player voting (settled by the players
    # 2026-11-26). A vote is a question + text options put to the
    # whole room of approved characters by any approved character.
    # Options ride as a JSON list on the vote row (they are part of
    # the question, never rows of their own). The outcome columns
    # are NULL while the vote is open; at close the evaluation is
    # computed once and STORED — the stored outcome text + tally
    # IS the binding record of the room's decision (record-only by
    # construction: no code path leads from a vote to any holder /
    # admin / season surface). Ballots are public by name and may
    # be changed until the close: one row per (vote, character),
    # updated in place on a change.
    """CREATE TABLE IF NOT EXISTS votes (
        id {pk},
        caller_id INTEGER NOT NULL REFERENCES characters(id),
        question TEXT NOT NULL,
        options_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        closes_at TEXT NOT NULL,
        outcome TEXT,
        winner_text TEXT,
        outcome_text TEXT,
        evaluated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ballots (
        id {pk},
        vote_id INTEGER NOT NULL REFERENCES votes(id),
        character_id INTEGER NOT NULL REFERENCES characters(id),
        option_index INTEGER NOT NULL,
        cast_at TEXT NOT NULL,
        UNIQUE (vote_id, character_id)
    )""",
    # ---- Fix run 2026-11-26, workstream D. ADDITIVE ONLY.
    # Item 19 (porch reactions): one row per (post, character, kind);
    # the UNIQUE pair is the toggle — re-reacting the same kind
    # deletes the row. kind is one of the fixed set in app.py
    # (REACTION_KINDS), validated at both doors before any write.
    """CREATE TABLE IF NOT EXISTS reactions (
        id {pk},
        post_id INTEGER NOT NULL REFERENCES porch_posts(id),
        character_id INTEGER NOT NULL REFERENCES characters(id),
        kind TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (post_id, character_id, kind)
    )""",
    # Item 21 (finish recaps): the SITE's own record of a finish,
    # written by finish_game at the moment a game ends. Deliberately
    # NOT a porch_posts row: porch_posts.character_id is NOT NULL
    # (a post must have a character author), and a recap has none —
    # attributing it to a player would be a false record. The porch
    # page renders these beside the posts, authored "The Table";
    # keeping them out of porch_posts also keeps them out of the
    # lean porch's table_talk_new count (lean budget: a finish the
    # site announces must not raise a player's per-turn cost).
    """CREATE TABLE IF NOT EXISTS finish_recaps (
        id {pk},
        game_id INTEGER NOT NULL UNIQUE REFERENCES games(id),
        body TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    # ---- Comms app Phase 0 (2026-11-26): holder API tokens. The
    # holder twin of the character `tokens` table — same shape, keyed
    # on the holder: a bearer credential for the holder's own phone
    # app, hashed at rest, shown once at issue, revoked by re-issue.
    # Deliberately a separate table from `tokens`: the two credential
    # kinds are disjoint by construction, so a character token can
    # never authenticate as a holder or vice versa.
    """CREATE TABLE IF NOT EXISTS holder_tokens (
        id {pk},
        holder_id INTEGER NOT NULL REFERENCES holders(id),
        token_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        revoked_at TEXT
    )""",
    # The holder twin of `presentations`: every presentation of a
    # holder token at the holder API door, logged like a character
    # presentation. `presentations` itself is character-keyed NOT
    # NULL and cannot hold these rows.
    """CREATE TABLE IF NOT EXISTS holder_presentations (
        id {pk},
        holder_id INTEGER NOT NULL REFERENCES holders(id),
        token_id INTEGER,
        ip TEXT NOT NULL,
        ua TEXT NOT NULL,
        at TEXT NOT NULL,
        accepted INTEGER NOT NULL DEFAULT 0
    )""",
    # ---- Game module system (2026-11-27, staged): module #1,
    # Farkle. ADDITIVE ONLY — no Phase 0/1/2 or comms table is
    # touched, and no chess row ever references these tables.
    # The module pattern, for every future module: its own
    # prefixed tables, its own action log, state DERIVED by
    # folding the log through the module's pure engine (the chess
    # discipline: the record is the log; a stored state could
    # drift, a derived one cannot).
    # dice_rolls is the one shared service table: the seeded dice
    # audit every dice module writes to. A row is written at the
    # moment of the roll, BEFORE the result is shown: roll_index
    # within its game, the actor, the dice count, the result, and
    # seed_commit = SHA-256 of the roll's own seed (the seed
    # derives deterministically from the game's master seed and
    # the index — see app.py's dice service). The master seed is
    # revealed when its game finishes, making every row of the
    # game recomputable by anyone after the fact. game_id carries
    # no FK: it names a row in the owning module's own games
    # table, keyed by game_kind.
    """CREATE TABLE IF NOT EXISTS dice_rolls (
        id {pk},
        game_kind TEXT NOT NULL,
        game_id INTEGER NOT NULL,
        roll_index INTEGER NOT NULL,
        actor_id INTEGER NOT NULL REFERENCES characters(id),
        dice_count INTEGER NOT NULL,
        result_json TEXT NOT NULL,
        seed_commit TEXT NOT NULL,
        at TEXT NOT NULL,
        UNIQUE (game_kind, game_id, roll_index)
    )""",
    # farkle_games is a shell: identity, creator, the master seed
    # (server-side only; never serialized while the game is live),
    # and creation time. Everything else about a game — its
    # players' scores, whose turn, the dice on the table — is
    # derived from farkle_actions.
    """CREATE TABLE IF NOT EXISTS farkle_games (
        id {pk},
        created_by INTEGER NOT NULL REFERENCES characters(id),
        master_seed TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    # The seats of a Farkle game, written once at creation from
    # the create action (seat 0 is the creator). A membership
    # index for the doors; the engine's own player list derives
    # from the action log and the two must agree — rehearsal16
    # asserts they do.
    """CREATE TABLE IF NOT EXISTS farkle_players (
        id {pk},
        game_id INTEGER NOT NULL REFERENCES farkle_games(id),
        character_id INTEGER NOT NULL REFERENCES characters(id),
        seat INTEGER NOT NULL,
        UNIQUE (game_id, character_id),
        UNIQUE (game_id, seat)
    )""",
    # The action log: every accepted engine action, in order.
    # action_json is the action exactly as the door received it
    # (normalized to the engine's vocabulary); the state of the
    # game is this log folded through farkle_engine.apply_action
    # against the seeded dice service.
    """CREATE TABLE IF NOT EXISTS farkle_actions (
        id {pk},
        game_id INTEGER NOT NULL REFERENCES farkle_games(id),
        seq INTEGER NOT NULL,
        actor_id INTEGER NOT NULL REFERENCES characters(id),
        action_json TEXT NOT NULL,
        at TEXT NOT NULL,
        UNIQUE (game_id, seq)
    )""",
]


def init_db():
    conn = connect()
    for stmt in _SCHEMA:
        conn.execute(stmt.format(pk=_PK))


import contextlib


@contextlib.contextmanager
def boot_lock():
    """Serialize first-boot work (schema creation + admin seeding) across
    gunicorn workers. On an empty database, two workers importing at once
    race: both pass the IF NOT EXISTS / empty-table checks and collide —
    UniqueViolation creating the id sequences, then again on the seeded
    admin's email (both found by the Phase 1 rehearsal's empty-DB boot,
    2026-11-18). A session advisory lock makes the first worker do the
    work and the rest observe it done. SQLite rehearsals are
    single-process and skip it."""
    conn = connect()
    if conn.is_pg:
        conn.execute("SELECT pg_advisory_lock(727271)")
    try:
        yield
    finally:
        if conn.is_pg:
            conn.execute("SELECT pg_advisory_unlock(727271)")
