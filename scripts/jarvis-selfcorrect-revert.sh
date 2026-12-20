#!/usr/bin/env bash
# Undo a Jarvis self-correction run. Usage: jarvis-selfcorrect-revert.sh [STAMP|last]
# Lists backups when called with "list".
set -euo pipefail
SC=/mnt/ssd/voice-assistant/selfcorrect
if [ "${1:-last}" = list ]; then ls -1 "$SC/backups"; exit 0; fi
STAMP=${1:-last}
[ "$STAMP" = last ] && STAMP=$(ls -1 "$SC/backups" | sort | tail -1)
D="$SC/backups/$STAMP"; [ -f "$D/manifest.json" ] || { echo "no backup $STAMP"; exit 1; }
sudo python3 - "$D" << 'PY'
import json, shutil, sys, os
from pathlib import Path
d = Path(sys.argv[1]); m = json.loads((d / "manifest.json").read_text())
for path, key in m.items():
    p = Path(path)
    if key is None:
        p.unlink(missing_ok=True); print("removed", p)
    else:
        shutil.copy2(d / key, p); print("restored", p)
    if p.name == "settings.json" and p.exists():
        os.chown(p, 1000, 1000)
PY
echo "- reverted $STAMP on $(TZ=America/Los_Angeles date '+%F %T %Z')" | sudo tee -a "$SC/changelog.md" >/dev/null
curl -s -XPOST http://127.0.0.1:10312/reload >/dev/null || true
docker restart wyoming-speech-to-phrase >/dev/null
python3 - << 'PY'
import importlib.util
from pathlib import Path
spec = importlib.util.spec_from_file_location("cfg", Path.home() / "src/voice-assistant/scripts/configure-ha.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
u, p = m.load_creds(); t = m.login(u, p); del p
ws = m.HassWS(m.BASE, t); ws.call({"type": "call_service", "domain": "conversation", "service": "reload", "service_data": {}}); ws.close()
print("HA sentences reloaded")
PY
