import subprocess
import sys
from pathlib import Path
from shutil import copyfile

import pytest

from tools.check_sdk_wheel import sdk_version


def test_sdk_ref_uses_host_pin_from_any_working_directory(tmp_path: Path) -> None:
    host = tmp_path / "host"
    script = host / "tools" / "check_sdk_wheel.py"
    script.parent.mkdir(parents=True)
    copyfile(Path(__file__).parents[1] / "tools" / script.name, script)
    (host / "requirements.txt").write_text(
        "# mcbe-ws-sdk==1.0.0\nmcbe-ws-sdk-extra==1.2.3\n  mcbe-ws-sdk == 12.34.56  # release\n",
        encoding="utf-8",
    )
    output = subprocess.check_output(
        [sys.executable, "-S", str(script), "--print-sdk-ref"], cwd=tmp_path, text=True
    )
    assert output.strip() == "refs/tags/v12.34.56"


@pytest.mark.parametrize(
    "content",
    [
        "pydantic-ai==2.0.0",
        "mcbe-ws-sdk>=1.0.0",
        "mcbe-ws-sdk==1.0.*",
        "mcbe-ws-sdk==1.0.0\nMCBE_WS_SDK==2.0.0",
        "mcbe-ws-sdk==1.0.0\nmcbe-ws-sdk>=1",
    ],
)
def test_sdk_ref_rejects_missing_unpinned_or_ambiguous_sdk(tmp_path: Path, content: str) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit, match="mcbe-ws-sdk"):
        sdk_version(requirements)
