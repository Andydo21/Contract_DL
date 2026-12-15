#!/usr/bin/env bash
# Every functional test case of Hùng's part, in order, against the running Docker app and the real model.
# Needs: Docker up (web, summary-worker, ai, postgres), the model server in .env (SUMMARY_LLM_URL), and for TC-TT-16 the
# local extraction runtime on port 8010 (start-a3-inference.ps1). Accounts are locked again at the end, whatever happens.
set -u
cd "$(dirname "$0")"
export PYTHONIOENCODING=utf-8
trap 'python doi_url_mo_hinh.py dung >/dev/null 2>&1; python seed_runner.py cleanup' EXIT
python seed_runner.py seed "$1-API"
python tc_phase_a.py > phase_a.log 2>&1
python doi_url_mo_hinh.py sai && python tc_offline.py > offline.log 2>&1
python doi_url_mo_hinh.py dung && python tc_online.py > online.log 2>&1
python seed_runner.py seed "$1-UI" && python chuan_bi_ui.py
python ui_e2e_v4.py > e2e.log 2>&1
sleep 65  # the summary allows 10 requests a minute and e2e ends on that limit
python ui_extra_v4.py > extra.log 2>&1
python tc_moi.py > moi.log 2>&1
python extra_checks.py > checks.log 2>&1
python build_tc.py > build.log 2>&1
echo "--- xong"
