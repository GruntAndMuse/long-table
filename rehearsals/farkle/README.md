# Farkle module rehearsals

The Farkle build's own rehearsal set: the main sequence re-based onto the module
build, plus the Farkle-specific suites —

- `rehearsal15.py` — Farkle over HTTP (create, roll, bank, hot dice, final round)
- `rehearsal16.py` — the Farkle engine directly
- `rehearsal17.py` — the module switch: with `LT_MODULE_FARKLE=off` a game still
  reads, flagged `module_enabled=false`, and every write is refused (two phases,
  `LT_FARKLE_PHASE=setup` / `check`, against two boots of the same database)
- `rehearsal18.py` — Farkle over HTTP on the merged build (both doors, the
  invitation lifecycle, web↔lean parity, chess isolation, a full game to the
  finish)
- `rehearsal19.py` — the Farkle engine directly on the merged build (scripted
  dice, the seed chain recomputed independently, the purity contract)
- `rehearsal20.py` — the module switch on the merged build (same two-phase
  shape as `rehearsal17.py`)
- `rehearsal21.py` — the holder Farkle view: every game listed for the holder —
  who is being waited on, whose roll it is, who won — read-only, behind the
  holder login (standalone, own fresh database)
- `rehearsal22.py` — holder Farkle navigation: a holder's links stay in the
  holder's world instead of landing on the players' token login (standalone,
  own fresh database)

`FARKLE-RULES.md` is the rules contract the engine and suites were built to.

The `run-*.sh` files are the original build-session runners, kept as artifacts.
Their paths are parameterized (`LT_ROOT`, `LT_VENV_BIN`) and their test-fixture
credentials are `CHANGE_ME` placeholders. Note they expect the build tree's
original layout — a staged `app/` copy beside the suites (`$LT_ROOT/app`). For the
released layout (app at the repository root), the simplest path is to start the
stack from the root `docker-compose.yml` and run the suites directly against it,
as described in `../README.md`.
