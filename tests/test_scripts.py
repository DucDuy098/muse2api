"""Runs each script-style test in its own interpreter: they run their checks at import and the cached
`app` module keeps the data dir of whichever file imported it first."""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
SCRIPTS = ['test_account_browser_isolation.py', 'test_account_workflows.py', 'test_async_images.py',
           'test_generation_modes.py', 'test_generation_tools.py', 'test_studio_chat.py']


@pytest.mark.parametrize('name', SCRIPTS)
def test_script(name):
    r = subprocess.run([sys.executable, str(HERE / name)], cwd=HERE.parent, capture_output=True,
                       text=True, encoding='utf-8', errors='replace', timeout=600)
    assert r.returncode == 0 and 'PASS' in r.stdout, (r.stdout + r.stderr)[-3000:]
