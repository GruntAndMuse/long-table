#!/bin/bash
# Farkle build, session 1 — local (SQLite) rehearsal: vacancy
# pre-pass on its own fresh DB, then the full suite sequence in
# order on a second fresh DB (rehearsal14 last; rehearsal15/16,
# the Farkle suites, run after — see run-farkle-local.sh).
# Modeled on fix-run/item30/run-local.sh: gunicorn, pre-seeded
# single-process first (the known fresh-SQLite boot race).
set -u
ROOT="${LT_ROOT:-$(cd "$(dirname "$0")" && pwd)}"
VENV="${LT_VENV_BIN:-$(dirname "$(command -v python3)")}"
export LT_ADMIN_EMAIL=admin@lane.test
export LT_ADMIN_PASSWORD=CHANGE_ME
export LT_COOKIE_SECURE=0
mkdir -p "$ROOT/logs-local"

boot() { # dbfile port
  rm -f "$1"
  cd "$ROOT/app" || return 1
  DATABASE_URL="sqlite:///$1" $VENV/python -c "import app" >/dev/null 2>&1
  DATABASE_URL="sqlite:///$1" $VENV/gunicorn --workers 2 --threads 4 \
    --bind 127.0.0.1:$2 app:app >"$ROOT/logs-local/server-$2.log" 2>&1 &
  echo $!
  for i in $(seq 1 50); do
    curl -s -o /dev/null "http://127.0.0.1:$2/login" && return 0
    sleep 0.4
  done
  return 1
}

VDB=/tmp/lt-farkle-vacancy.db
VPID=$(boot "$VDB" 8218) || { echo BOOT-FAIL-VACANCY; exit 1; }
cd "$ROOT"
$VENV/python rehearsal4.py http://127.0.0.1:8218 --vacancy \
  > logs-local/rehearsal4-vacancy.log 2>&1
echo "vacancy exit: $?"
kill "$VPID" 2>/dev/null; wait "$VPID" 2>/dev/null

MDB=/tmp/lt-farkle-main.db
MPID=$(boot "$MDB" 8219) || { echo BOOT-FAIL-MAIN; exit 1; }
cd "$ROOT"
FAIL=0
for s in rehearsal rehearsal1 rehearsal-api rehearsal2 rehearsal3 \
         rehearsal4 rehearsal5 rehearsal6 rehearsal7 rehearsal8 \
         rehearsal9 rehearsal10 rehearsal11 rehearsal12 rehearsal13 \
         rehearsal14; do
  LT_REHEARSAL_DB="$MDB" $VENV/python $s.py http://127.0.0.1:8219 \
    > "logs-local/$s.log" 2>&1
  rc=$?
  echo "$s exit: $rc"
  [ $rc -ne 0 ] && FAIL=1
done
kill "$MPID" 2>/dev/null; wait "$MPID" 2>/dev/null
echo "OVERALL: $([ $FAIL -eq 0 ] && echo ALL-SUITES-OK || echo FAILURES-PRESENT)"
grep -c "^PASS" logs-local/*.log
grep -h "^FAIL" logs-local/*.log || true
