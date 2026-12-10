"""Package committed Family App files (including launchers) for a tagged release."""
from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent


def main(tag):
    if not re.fullmatch(r'v\d+\.\d+\.\d+', tag):
        raise SystemExit('Usage: python pack_release.py vMAJOR.MINOR.PATCH [commit]')
    commit = sys.argv[2] if len(sys.argv) > 2 else tag
    prefix = 'family-app-' + tag
    target = ROOT / 'dist' / (prefix + '.zip')
    target.parent.mkdir(exist_ok=True)
    subprocess.run(['git', 'archive', '--format=zip', '--prefix=' + prefix + '/',
                    '-o', str(target), commit], cwd=ROOT, check=True)
    with ZipFile(target) as package:
        if package.testzip():
            raise ValueError('Archive verification failed')
    print(target)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '')
