# Validation status: BLOCKED — not a completed offline bundle

Date: 2026-12-03
Source: step04_preparation_kit.zip, supplied by the user.
The six preparation-kit files are preserved unchanged. No dependency versions were changed.

| Component | Required | Available |
| --- | --- | --- |
| OS | Rocky Linux 9.5 | Debian GNU/Linux 13.7 |
| Architecture | x86_64 | x86_64 |
| glibc | 2.34 | 2.41 |
| CPython | 3.13.18, GIL | 3.13.5, GIL |
| uv | 0.13.12 | 0.13.9 |

## Executed checks

- PASS: official https://pypi.org/simple/ and https://download.pytorch.org/whl/cpu/ returned HTTP 200 using normal TLS certificate verification.
- PASS: bash -n prepare.sh and bash -n install.sh.
- PASS: pyproject.toml parsing and both Python scripts' syntax parsing.
- FAIL: bash prepare.sh exited 1 at the first interpreter assertion: expected 3.13.18, found 3.13.5.
- NOT RUN: dependency resolution, uv.lock export, hashed requirements, wheel downloads, offline venv installation, pip check, import tests, functional smoke tests.
- NOT RUN: Rocky Linux 9.5 / glibc 2.34 execution; no matching execution environment was available.

No TLS bypass, source build, version substitution, system modification, or Private repository access was performed. There is no completed step04-offline.tar.gz and no validated wheelhouse. The checksums here cover preparation scripts only, not a resolved environment.

## Static review notes for the approved preparation host

- prepare.sh correctly stops on a mismatched Python/glibc/uv and requires binary wheels. torch is explicitly assigned to the official CPU index.
- The manifest contains 17 direct dependencies; most have no exact version pin. The final resolved versions must come from the actual uv.lock, which has not been generated.
- Run in a clean configuration: inherited pip/uv environment variables and user/global configuration must not introduce alternate indexes, trusted-host settings, or TLS bypass. PIP_CONFIG_FILE alone does not clear inherited PIP_* environment variables. Default PyPI behavior must not be overridden by host configuration.
- prepare.sh uses --offline and --no-index for uv installation. These flags do not establish OS-level network isolation for subsequent arbitrary test code. For strict no-network validation, run the installation and functional checks in an approved network-disabled execution environment.
- The script checks Linux/glibc but not Rocky release identity; record /etc/os-release on the actual preparation/test host.
- Application compatibility and production data/model tests are outside the synthetic smoke-test scope.

## Resume

Use an approved Rocky Linux 9.5 x86_64 host with glibc 2.34, trusted CPython 3.13.18 GIL, uv 0.13.12 and pip. Keep all prerequisite assertions. Resolve and download using only the two approved official sources with TLS verification enabled and no source builds. Record host/tool provenance, the resolved lock and wheel hashes, and offline installation/test logs. Only after every required check passes may the final bundle be described as validated.
