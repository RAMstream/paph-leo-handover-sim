#!/usr/bin/env bash
# Run from the project root, after the four research profiles have passed replay verification.
set -euo pipefail
umask 077
py=${PAPH_PYTHON:-"$PWD/.venv/bin/python"}
run=${PAPH_RUN_DIR:?missing PAPH_RUN_DIR}
store=$PWD/artifacts
ui=$store/ui
submission=$store/submission
export UV_OFFLINE=1 PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
case ${1:-} in
  rehearsal)
    api_port=18180; ui_port=15173
    origin="http://127.0.0.1:$ui_port"; export PAPH_API_ORIGIN="http://127.0.0.1:$api_port"
    children=()
    cleanup() { if (( ${#children[@]} )); then kill -TERM "${children[@]}" 2>/dev/null || :; wait "${children[@]}" 2>/dev/null || :; fi; }
    trap cleanup EXIT; trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM
    "$py" -m paph.cli serve --host 127.0.0.1 --port "$api_port" --allow-origin "$origin" --store-root "$store" \
      --calibration "$store/calibration/demo" --calibration "$PWD/src/paph/resources/fixtures/calibration" >"$run/rehearsal-api.log" 2>&1 & children+=("$!")
    (cd frontend && exec node ../node_modules/vite/bin/vite.js --host 127.0.0.1 --port "$ui_port" --strictPort) >"$run/rehearsal-vite.log" 2>&1 & children+=("$!")
    "$py" - "$origin" "${children[@]}" <<'PY'
import json, os, sys, time, urllib.error, urllib.request
until = time.monotonic()+45
while True:
    for pid in sys.argv[2:]: os.kill(int(pid), 0)
    try:
        with urllib.request.urlopen(sys.argv[1]+'/api/v1/health',timeout=2) as response:
            if json.load(response)['status']=='ok': break
    except (OSError, ValueError, KeyError): pass
    if time.monotonic() >= until: raise SystemExit('Local-only workbench failed readiness; see rehearsal-{api,vite}.log')
    time.sleep(.3)
PY
    node frontend/e2e/rehearse.mjs --url "$origin" --store "$store" --output "$ui/rehearsal.json"
    ;;
  materials)
    "$py" -m paph.cli materials --benchmark "$store/benchmarks" --output "${PAPH_MATERIALS_OUTPUT:-$submission}"
    ;;
  offline-audit)
    scratch=$("$py" - "$store/.cloud-job" "$submission/submission.zip" <<'PY'
from pathlib import Path
import sys
from scripts.cloud_job.stages import audit_scratch
print(audit_scratch(*map(Path, sys.argv[1:])))
PY
    )
    receipt=$submission/offline-audit.json
    dir=$(mktemp -d "$submission/.audit-receipt-XXXXXXXX")
    trap 'rm -rf -- "$dir"' EXIT
    trusted=()
    if [[ -v PAPH_ARCHIVE_SHA256 ]]; then trusted=(--sha256 "$PAPH_ARCHIVE_SHA256"); fi
    "$py" scripts/verify_offline.py --archive "$submission/submission.zip" "${trusted[@]}" --scratch "$scratch" --receipt "$dir/receipt.json"
    if [[ -e $receipt ]]; then
      cmp "$receipt" "$dir/receipt.json"  # crash after audit publication but before checkpoint
    else
      ln "$dir/receipt.json" "$receipt"
    fi
    ;;
  *) echo 'usage: deliver.sh rehearsal|materials|offline-audit' >&2; exit 2 ;;
esac
