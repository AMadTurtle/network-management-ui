#!/usr/bin/env bash
# Run every test script; each prints PASS/FAIL lines and exits non-zero on failure.
cd "$(dirname "$0")/.." || exit 1
fail=0
for t in tests/test_*.py; do
  if python3 "$t" >/tmp/nethub-test.out 2>&1; then echo "ok    $t"; else echo "FAIL  $t"; tail -15 /tmp/nethub-test.out; fail=1; fi
done
exit $fail
