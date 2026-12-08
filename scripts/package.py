#!/usr/bin/env python3
"""Package only the manager; never builds or embeds a GTI compiler."""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]


def declared_version():
    manifest = re.search(r'^version = "(\d+\.\d+\.\d+)"$', (ROOT / 'gti.toml').read_text(), re.M)
    source = re.search(r'GTIUP_VERSION = "(\d+\.\d+\.\d+)"', (ROOT / 'src/version.gti').read_text())
    if not manifest or not source or manifest[1] != source[1]:
        raise SystemExit('gti.toml and src/version.gti must declare the same X.Y.Z version')
    return manifest[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--print-version', action='store_true')
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--platform', choices=['linux-x64', 'darwin-arm64'])
    parser.add_argument('--libarchive', type=Path, help='linux-libarchive.sh prefix (Linux only)')
    parser.add_argument('--output', type=Path, default=Path('dist'))
    args = parser.parse_args()
    version = declared_version()
    if args.print_version:
        print(version)
        return
    if not args.binary or not args.platform:
        parser.error('--binary and --platform are required')
    reported = subprocess.check_output([str(args.binary.resolve()), '--version'], text=True).strip()
    if reported != f'gtiup {version}':
        raise SystemExit(f'binary reports {reported!r}, expected gtiup {version}')

    licenses = [ROOT / 'LICENSE', ROOT / 'licenses/tomlplusplus.txt']
    if args.platform == 'linux-x64':
        if not args.libarchive:
            parser.error('--libarchive is required on Linux')
        licenses += [args.libarchive / 'COPYING', ROOT / 'licenses/zlib.txt']
    notice = '\n\n'.join(
        f'===== {path.relative_to(ROOT) if path.is_relative_to(ROOT) else "libarchive " + path.name} =====\n'
        + path.read_text() for path in licenses)

    args.output.mkdir(parents=True, exist_ok=True)
    name = f'gtiup-{args.platform}'
    target = args.output / name
    shutil.copyfile(args.binary, target)
    target.chmod(0o755)
    notices = args.output / f'{name}.licenses.txt'
    notices.write_text(notice)
    archive = args.output / f'gtiup-v{version}-{args.platform}.tar.gz'
    with tarfile.open(archive, 'w:gz') as stream:
        stream.add(target, arcname='bin/gtiup')
        stream.add(notices, arcname='LICENSES.txt')
        stream.add(ROOT / 'README.md', arcname='README.md')
    for path in (target, archive):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        (args.output / f'{path.name}.sha256').write_text(f'{digest}  {path.name}\n')
    print(target, archive)


if __name__ == '__main__':
    main()
