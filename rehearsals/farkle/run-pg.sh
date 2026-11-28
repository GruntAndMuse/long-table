#!/bin/bash
# Farkle build, session 1 — FULL Postgres sequence against the
# staged tree, on the throwaway LOCAL Postgres (port 54399,
# binaries under /tmp/pgbin — see BUILD-RECORD.md for the recipe).
# Vacancy on its own fresh database, then all suites in the
# established order on a second fresh database. LT_REHEARSAL_DB
# stays UNSET (rehearsal9's aged-pick checks take their documented
# PG skip path); rehearsal15 reads its audit handle from
# LT_REHEARSAL_PG_URL instead.
set -u
ROOT="${LT_ROOT:-$(cd "$(dirname "$0")" && pwd)}"
VENV="${LT_VENV_BIN:-$(dirname "$(command -v python3)")}"
PGBIN=/tmp/pgbin/postgresql_binaries/postgresql-18.6.0-x86_64-unknown-linux-gnu/bin
export LT_ADMIN_EMAIL=admin@lane.test
export LT_ADMIN_PASSWORD=CHANGE_ME
export LT_COOKIE_SECURE=0
unset LT_REHEARSAL_DB
mkdir -p "$ROOT/logs-pg"

psql_admin() { "$PGBIN/psql" -h /tmp/pgsock -p 54399 -U postgres -d postgres -v ON_ERROR_STOP=1 -q "$@"; }

fresh_db() { # name
  psql_admin -c "DROP DATABASE IF EXISTS $1" -c "CREATE DATABASE $1 OWNER lt"
}

boot() { # dbname port
  cd "$ROOT/app" || return 1
  DATABASE_URL="postgres://lt:CHANGE_ME@127.0.0.1:54399/$1" \
    $VENV/python -c "import app" >/dev/null 2>&1
  DATABASE_URL="postgres://lt:CHANGE_ME@127.0.0.1:54399/$1" \
    $VENV/gunicorn --workers 2 --threads 4 \
    --bind 127.0.0.1:$2 app:app >"$ROOT/logs-pg/server-$2.log" 2>&1 &
  echo $!
  for i in $(seq 1 50); do
    curl -s -o /dev/null "http://127.0.0.1:$2/login" && return 0
    sleep 0.4
  done
  return 1
}

fresh_db lt_farkle_vac
VPID=$(boot lt_farkle_vac 8238) || { echo BOOT-FAIL-VACANCY; exit 1; }
cd "$ROOT"
$VENV/python rehearsal4.py http://127.0.0.1:8238 --vacancy \
  > logs-pg/rehearsal4-vacancy.log 2>&1
echo "vacancy exit: $?"
kill "$VPID" 2>/dev/null; wait "$VPID" 2>/dev/null

fresh_db lt_farkle_main
export LT_REHEARSAL_PG_URL="postgres://lt:CHANGE_ME@127.0.0.1:54399/lt_farkle_main"
MPID=$(boot lt_farkle_main 8239) || { echo BOOT-FAIL-MAIN; exit 1; }
cd "$ROOT"
FAIL=0
for s in rehearsal rehearsal1 rehearsal-api rehearsal2 rehearsal3 \
         rehearsal4 rehearsal5 rehearsal6 rehearsal7 rehearsal8 \
         rehearsal9 rehearsal10 rehearsal11 rehearsal12 rehearsal13 \
         rehearsal14 rehearsal15 rehearsal16; do
  $VENV/python $s.py http://127.0.0.1:8239 \
    > "logs-pg/$s.log" 2>&1
  rc=$?
  echo "$s exit: $rc"
  [ $rc -ne 0 ] && FAIL=1
done
kill "$MPID" 2>/dev/null; wait "$MPID" 2>/dev/null
echo "OVERALL: $([ $FAIL -eq 0 ] && echo ALL-SUITES-OK || echo FAILURES-PRESENT)"
grep -c "^PASS" logs-pg/*.log
grep -h "^FAIL" logs-pg/*.log || true
