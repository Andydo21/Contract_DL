#!/usr/bin/env bash
# Rerun of the main browser scenarios only (ui_e2e_v4.py), after the waits were fitted to a running extraction and the
# rate-limit case to the per-minute window. Accounts are locked again at the end, whatever happens.
set -u
cd "$(dirname "$0")"
export PYTHONIOENCODING=utf-8
trap 'python seed_runner.py cleanup' EXIT
mkdir -p lan3_truoc_sua_cho && cp e2e.log results_v4.json lan3_truoc_sua_cho/ 2>/dev/null
python seed_runner.py seed "$1-UI" && python chuan_bi_ui.py
python ui_e2e_v4.py > e2e.log 2>&1
python chup_h446.py > h446.log 2>&1
python build_tc.py > build.log 2>&1
echo "--- xong"
