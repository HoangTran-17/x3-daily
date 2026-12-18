import shutil
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest


@pytest.mark.parametrize("failure", ["pull", "push"])
def test_gold_sync_failure_does_not_block_pages(failure):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/daily.yml").read_text(encoding="utf-8")
    build, deploy = workflow.split("\n  deploy:\n", 1)
    _, after_gold = build.split("      - name: Commit gold history\n", 1)
    gold_step, pages_step = after_gold.split("      - uses: actions/upload-pages-artifact@v3\n", 1)
    settings, script = gold_step.split("        run: |\n", 1)
    fake_git = dedent('''
        fail_command=$1
        git() {
          if [ "$1" = "$fail_command" ]; then
            echo "git $1 failed" >&2
            return 9
          fi
          if [ "$1" = diff ]; then
            return 1
          fi
        }
    ''')
    bash = shutil.which("bash")
    if bash:
        result = subprocess.run([bash, "-e", "-c", fake_git + dedent(script), "gold-sync", failure],
                                capture_output=True)
        assert result.returncode == 9
        assert f"git {failure} failed".encode() in result.stderr

    assert "continue-on-error: true" in [line.partition("#")[0].strip() for line in settings.splitlines()]
    assert pages_step.startswith("        with:\n          path: _site\n")
    assert deploy.startswith("    needs: build\n")
