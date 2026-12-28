"""The code of the demo page that has no browser part, tested with Node (page_api_test.mjs)."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).parent
JS = HERE.parents[1] / "demo" / "web" / "static" / "js"


@pytest.mark.skipif(shutil.which("node") is None and not os.environ.get("CI"), reason="node is not installed")
def test_the_long_call_of_the_page(tmp_path):
    shutil.copytree(JS, tmp_path / "js")
    (tmp_path / "package.json").write_text('{"type": "module"}')  # the page loads its files as modules
    run = subprocess.run(["node", "--test", str(HERE / "page_api_test.mjs")], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PAGE_API": (tmp_path / "js" / "api.js").as_uri()})
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
