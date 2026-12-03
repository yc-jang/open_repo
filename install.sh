#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
# Run from the extracted bundle. Supply existing uv and venv Python paths.
UV=${UV:?Set UV to the existing uv executable path}
PY=${PY:?Set PY to the existing virtual environment Python path}
[[ $("$UV" --version | awk '{print $2}') == 0.13.12 ]]
"$PY" - <<'PY'
import os, platform, sys
assert sys.version_info[:3] == (3, 13, 18)
assert platform.system() == 'Linux' and platform.machine() == 'x86_64'
assert os.confstr('CS_GNU_LIBC_VERSION') == 'glibc 2.34'
assert sys.prefix != sys.base_prefix, 'Use the intended virtual environment'
assert sys._is_gil_enabled()
PY
sha256sum -c SHA256SUMS
# Exact sync removes packages not in the exported lock. Use a dedicated venv only.
"$UV" pip sync --no-cache --python "$PY" --offline --no-index --no-build \
  --find-links wheelhouse --require-hashes requirements.txt
