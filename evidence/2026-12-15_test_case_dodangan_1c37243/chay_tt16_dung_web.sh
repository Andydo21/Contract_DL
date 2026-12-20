#!/usr/bin/env bash
# TC-TT-16 by hand with the summary run held (tt16_dung_web.py). Containers are resumed and accounts locked at the end.
set -u
cd "$(dirname "$0")"
export PYTHONIOENCODING=utf-8
trap 'for c in riskdl_web riskdl_ai; do [ "$(docker inspect -f {{.State.Status}} $c)" = paused ] && docker unpause $c; done; python seed_runner.py cleanup' EXIT
python seed_runner.py seed "$1-TT16B"
python tt16_dung_web.py > tt16_dung_web.log 2>&1
echo "--- xong"
