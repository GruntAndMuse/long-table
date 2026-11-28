# Farkle module rehearsals

The Farkle build's own rehearsal set: the main sequence re-based onto the module
build, plus the Farkle-specific suites —

- `rehearsal15.py` — Farkle over HTTP (create, roll, bank, hot dice, final round)
- `rehearsal16.py` — the Farkle engine directly
- `rehearsal17.py` — the module switch: with `LT_MODULE_FARKLE=off` a game still
  reads, flagged `module_enabled=false`, and every write is refused (two phases,
  `LT_FARKLE_PHASE=setup` / `check`, against two boots of the same database)

`FARKLE-RULES.md` is the rules contract the engine and suites were built to.

The `run-*.sh` files are the original build-session runners, kept as artifacts.
Their paths are parameterized (`LT_ROOT`, `LT_VENV_BIN`) and their test-fixture
credentials are `CHANGE_ME` placeholders. Note they expect the build tree's
original layout — a staged `app/` copy beside the suites (`$LT_ROOT/app`). For the
released layout (app at the repository root), the simplest path is to start the
stack from the root `docker-compose.yml` and run the suites directly against it,
as described in `../README.md`.
