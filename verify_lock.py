"""Check PyPI artifact URLs and SHA256 digests in a uv lock file over verified HTTPS."""
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import quote, urlsplit


def fetch_release(name, version):
    url = f'https://pypi.org/pypi/{quote(name, safe="")}/{quote(version, safe="")}/json'
    result = subprocess.run(
        ['curl', '-q', '--fail', '--silent', '--show-error', '--proto', '=https',
         '--connect-timeout', '15', '--max-time', '60', url],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def verify(lock, fetch=fetch_release):
    packages = lock['package']
    count = files = 0
    for p in packages:
        source = p['source']
        if source == {'virtual': '.'}:
            continue
        name, version = p['name'], p['version']
        if source != {'registry': 'https://pypi.org/simple'} and source != {'registry': 'https://pypi.org/simple/'}:
            raise ValueError(f'{name}: unexpected package source')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name):
            raise ValueError('Invalid package name')
        artifacts = list(p.get('wheels', []))
        if 'sdist' in p:
            artifacts.append(p['sdist'])
        if not artifacts:
            raise ValueError(f'{name}: no artifact hashes')
        release = fetch(name, version)
        allowed = {(f['url'], 'sha256:' + f['digests']['sha256']) for f in release['urls']}
        for item in artifacts:
            url, digest = item['url'], item['hash']
            if (urlsplit(url).scheme, urlsplit(url).netloc) != ('https', 'files.pythonhosted.org'):
                raise ValueError(f'{name}: unexpected artifact host')
            if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest) or (url, digest) not in allowed:
                raise ValueError(f'{name}=={version}: URL or SHA256 mismatch')
            files += 1
        count += 1
        print(f'OK {name}=={version}', flush=True)
    if not count:
        raise ValueError('No registry packages checked')
    return count, files


if __name__ == '__main__':
    try:
        with Path('uv.lock').open('rb') as f:
            n, m = verify(tomllib.load(f))
        print(f'PASS: {n} packages, {m} artifacts')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        sys.exit(1)
