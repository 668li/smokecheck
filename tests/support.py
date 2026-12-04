import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
EXAMPLES = ROOT / 'examples'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

NL = chr(10)
DEG = chr(176)


def run_cli(*args, cwd=None):
    env = dict(os.environ)
    env['PYTHONPATH'] = str(SRC) + os.pathsep + env.get('PYTHONPATH', '')
    env['PYTHONIOENCODING'] = 'utf-8'
    return subprocess.run(
        [sys.executable, '-X', 'utf8', '-m', 'smokecheck'] + [str(a) for a in args],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        env=env, cwd=str(cwd or ROOT), timeout=60)


class TmpMixin:
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)

    def write(self, name, text):
        path = self.tmp / name
        with open(path, 'w', encoding='utf-8', newline='') as fh:
            fh.write(text)
        return path

    def write_bytes(self, name, data):
        path = self.tmp / name
        with open(path, 'wb') as fh:
            fh.write(data)
        return path

    def write_json(self, name, obj):
        return self.write(name, json.dumps(obj))
