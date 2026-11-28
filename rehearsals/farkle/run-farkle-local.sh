#!/bin/bash
# Farkle suites only, on a fresh SQLite DB (fast iteration loop;
# run-all-local.sh is the full proof).
set -u
ROOT="${LT_ROOT:-$(cd "$(dirname "$0")" && pwd)}"
VENV="${LT_VENV_BIN:-$(dirname "$(command -v python3)")}"
export LT_ADMIN_EMAIL=admin@lane.test
export LT_ADMIN_PASSWORD=CHANGE_ME
export LT_COOKIE_SECURE=0
mkdir -p "$ROOT/logs-local"
DB=/tmp/lt-farkle-solo.db
rm -f "$DB"
cd "$ROOT/app" || exit 1
DATABASE_URL="sqlite:///$DB" $VENV/python -c "import app" >/dev/null 2>&1
DATABASE_URL="sqlite:///$DB" $VENV/gunicorn --workers 2 --threads 4 \
  --bind 127.0.0.1:8249 app:app >"$ROOT/logs-local/server-8249.log" 2>&1 &
PID=$!
for i in $(seq 1 50); do
  curl -s -o /dev/null "http://127.0.0.1:8249/login" && break
  sleep 0.4
done
cd "$ROOT"
FAIL=0
for s in rehearsal15 rehearsal16; do
  LT_REHEARSAL_DB="$DB" $VENV/python $s.py http://127.0.0.1:8249 \
    > "logs-local/$s.log" 2>&1
  rc=$?
  echo "$s exit: $rc"
  [ $rc -ne 0 ] && FAIL=1
done
kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null
echo "OVERALL: $([ $FAIL -eq 0 ] && echo FARKLE-SUITES-OK || echo FAILURES-PRESENT)"
grep -h "^FAIL" logs-local/rehearsal15.log logs-local/rehearsal16.log || true
