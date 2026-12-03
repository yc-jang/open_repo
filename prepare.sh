#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
# Run in an approved internet-connected Linux x86_64 environment.
# UV and PY may be absolute paths to existing trusted tools.
UV=${UV:-uv}
PY=${PY:-python3.13}
"$PY" - <<'PY'
import platform, sys, os
assert sys.version_info[:3] == (3, 13, 18), sys.version
assert platform.system() == 'Linux' and platform.machine() == 'x86_64'
assert os.confstr('CS_GNU_LIBC_VERSION') == 'glibc 2.34'
assert sys._is_gil_enabled()
PY
[[ $("$UV" --version | awk '{print $2}') == 0.13.12 ]] || { echo 'uv 0.13.12 required' >&2; exit 1; }
"$PY" -m pip --version
# No source builds; no TLS exceptions. Use a fresh staging directory.
[[ ! -e wheelhouse && ! -e .verify-venv && ! -e uv.lock && ! -e requirements.txt ]] || { echo 'Use a fresh copy of the staging directory.' >&2; exit 1; }
"$UV" lock --python "$PY" --no-build
"$UV" export --locked --all-groups --no-emit-project --format requirements.txt --output-file requirements.txt
mkdir wheelhouse
# Versions and allowed hashes are fixed by the lock export.
# The CPU index supplies the torch +cpu wheel; hashes prevent substitutions.
PIP_CONFIG_FILE=/dev/null "$PY" -m pip download --only-binary=:all: --require-hashes \
  --index-url https://pypi.org/simple --extra-index-url https://download.pytorch.org/whl/cpu \
  --dest wheelhouse -r requirements.txt
"$UV" venv --python "$PY" .verify-venv --no-python-downloads
# Verify actual installation from wheels only, without network access.
"$UV" pip sync --no-cache --python .verify-venv/bin/python --offline --no-index --no-build \
  --find-links wheelhouse --require-hashes requirements.txt
"$UV" pip check --python .verify-venv/bin/python
.verify-venv/bin/python verify_environment.py
.verify-venv/bin/python smoke_test.py
sha256sum pyproject.toml uv.lock requirements.txt prepare.sh install.sh verify_environment.py smoke_test.py README.md wheelhouse/*.whl > SHA256SUMS
# Archive only the explicitly listed generic files and verified wheels.
tar -czf step04-offline.tar.gz pyproject.toml uv.lock requirements.txt prepare.sh install.sh verify_environment.py smoke_test.py README.md SHA256SUMS wheelhouse
sha256sum step04-offline.tar.gz > step04-offline.tar.gz.sha256
