#!/usr/bin/env bash
# Офлайн-тесты: никаких вызовов Telegram, Claude и Google.
# Запускать из папки volleybot:  bash tests/run_all.sh
set -u
fail=0
for t in tests/test_*.py; do
    echo "=== $t ==="
    python "$t" || fail=1
done
[ $fail -eq 0 ] && echo "ВСЁ ЗЕЛЁНОЕ" || echo "ЕСТЬ ПАДЕНИЯ"
exit $fail
