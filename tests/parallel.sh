#!/bin/sh
# Startet jede Testklasse in einem eigenen Prozess. Die Klassen teilen sich nichts.
cd "$(dirname "$0")/.." || exit 1
PYTHONPATH=src; export PYTHONPATH
sed -n 's/^class \([A-Za-z]*\)(Basis):.*/\1/p' tests/test_werkbote.py |
    xargs -P 8 -I{} sh -c 'aus=$("${PYTHON:-python3}" -W error::ResourceWarning -m unittest "tests.test_werkbote.$1" 2>&1); c=$?; printf "%s\n%s\n" "== $1" "$aus"; exit $c' _ {}
