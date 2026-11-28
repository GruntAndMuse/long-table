#!/bin/bash
# The module kill switch, proven on SQLite: boot enabled, run
# rehearsal17 phase=setup; reboot the SAME database with
# LT_MODULE_FARKLE=off, run phase=check.
set -u
ROOT="${LT_ROOT:-$(cd "$(dirname "$0")" && pwd)}"
VENV="${LT_VENV_BIN:-$(dirname "$(command -v python3)")}"
export LT_ADMIN_EMAIL=admin@lane.test
export LT_ADMIN_PASSWORD=CHANGE_ME
export LT_COOKIE_SECURE=0
export LT_FARKLE_STATE=/tmp/lt-farkle17-state.json
mkdir -p "$ROOT/logs-local"
DB=/tmp/lt-farkle17.db
rm -f "$DB" "$LT_FARKLE_STATE"

boot() { # extra-env...
  cd "$ROOT/app" || return 1
  env DATABASE_URL="sqlite:///$DB" "$@" $VENV/gunicorn \
    --workers 2 --threads 4 --bind 127.0.0.1:8259 app:app \
    >"$ROOT/logs-local/server-8259.log" 2>&1 &
  echo $!
  for i in $(seq 1 50); do
    curl -s -o /dev/null "http://127.0.0.1:8259/login" && return 0
    sleep 0.4
  done
  return 1
}

cd "$ROOT/app"
DATABASE_URL="sqlite:///$DB" $VENV/python -c "import app" >/dev/null 2>&1
PID=$(boot) || { echo BOOT-FAIL-ENABLED; exit 1; }
cd "$ROOT"
LT_FARKLE_PHASE=setup $VENV/python rehearsal17.py http://127.0.0.1:8259 \
  > logs-local/rehearsal17-setup.log 2>&1
echo "phase setup exit: $?"
kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null

PID=$(boot LT_MODULE_FARKLE=off) || { echo BOOT-FAIL-DISABLED; exit 1; }
LT_FARKLE_PHASE=check $VENV/python rehearsal17.py http://127.0.0.1:8259 \
  > logs-local/rehearsal17-check.log 2>&1
echo "phase check exit: $?"
kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null
grep -h "^PASS\|^FAIL" logs-local/rehearsal17-setup.log logs-local/rehearsal17-check.log
