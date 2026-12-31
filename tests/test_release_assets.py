import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest

from tools.release_assets import (
    PACKS,
    changelog_section,
    previous_tag,
    release_notes,
    verify_assets,
)


def test_notes_include_entire_requested_version_in_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("_version.py").write_text('__version__ = "2.8.0"\n')
    section = (
        "## [2.8.0] - 2026-12-15\nRelease intro\n\n"
        "### 升级必读\n- Upgrade both\n"
        "### 版本亮点\n- Relevant highlight\n"
        "### 细节\n#### 工具\n- Internal detail\n\n"
        "### 修复\n- Bug fix"
    )
    Path("CHANGELOG.md").write_text(
        f"## [Unreleased]\n- Next version\n\n{section}\n\n"
        "## [2.7.0]\n### 版本亮点\n- Old feature\n",
        encoding="utf-8",
    )
    body = release_notes("v2.8.0", "https://github.com/example/project", [])
    assert body.startswith(f"{section}\n\n## 安装与下载\n")
    assert "v2.8.0.mcaddon" in body
    assert "/blob/v2.8.0/CHANGELOG.md" in body and "/compare/" not in body
    assert "Next version" not in body and "Old feature" not in body
    with pytest.raises(ValueError, match="Host"):
        release_notes("v2.9.0", "", [])
    with pytest.raises(ValueError, match="vX.Y.Z"):
        release_notes("v2.8.0-rc.1", "", [])


def test_notes_require_nonempty_highlights():
    with pytest.raises(ValueError, match="版本亮点"):
        changelog_section("## [2.8.0]\n### 版本亮点\n\n### 其他\n- Not a highlight", "2.8.0")


def test_previous_release_ignores_unreleased_newer_and_divergent_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True, stderr=subprocess.STDOUT).strip()

    git("init", "-b", "master")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    git("commit", "--allow-empty", "-m", "base")
    git("tag", "v2.5.0")
    git("switch", "-c", "other")
    git("commit", "--allow-empty", "-m", "other")
    git("tag", "v2.7.9")
    git("switch", "master")
    git("commit", "--allow-empty", "-m", "release")
    for tag in ("v2.7.0", "v2.8.0", "v2.9.0"):
        git("tag", tag)
    assert previous_tag("v2.8.0", ["v2.9.0", "v2.8.0", "v2.7.9", "v2.5.0"]) == "v2.5.0"


def test_packaging_checks_both_archives(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = Path("source.zip")
    addon = Path("addon.mcaddon")
    version = "2.8.0"
    prefix = f"MCBE-AI-Agent-{version}/"
    manifests = [
        json.dumps({"header": {"version": [2, 8, 0], "uuid": f"pack-{idx}"}})
        for idx in range(len(PACKS))
    ]
    with ZipFile(source, "w") as archive:
        archive.writestr(prefix + "_version.py", '__version__ = "2.8.0"\n')
        for path, manifest in zip(PACKS, manifests, strict=True):
            on_disk = Path(path)
            on_disk.parent.mkdir(parents=True)
            on_disk.write_text(manifest)
            archive.writestr(prefix + path, manifest)
    with ZipFile(addon, "w") as archive:
        for idx, manifest in enumerate(manifests):
            archive.writestr(f"pack-{idx}/manifest.json", manifest)
    verify_assets(version, source, addon)
    with pytest.raises(ValueError, match="Host"):
        with ZipFile(source, "w") as archive:
            archive.writestr(prefix + "_version.py", '__version__ = "2.7.0"\n')
        verify_assets(version, source, addon)
    with ZipFile(source, "w") as archive:
        archive.writestr(prefix + "_version.py", '__version__ = "2.8.0"\n')
        for path, manifest in zip(PACKS, manifests, strict=True):
            archive.writestr(prefix + path, manifest)
    with ZipFile(addon, "w") as archive:
        archive.writestr("pack-0/manifest.json", manifests[0])
    with pytest.raises(ValueError, match="mcaddon"):
        verify_assets(version, source, addon)


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("new", "create upload publish"),
        ("draft", "upload publish"),
        ("public", ""),
        ("bad", "upload"),
    ],
)
def test_publish_only_exposes_a_verified_draft(tmp_path, scenario, expected):
    import os

    script = Path(__file__).resolve().parents[1] / "scripts" / "publish-release.sh"
    assets = tmp_path / "dist/release"
    assets.mkdir(parents=True)
    for name in ("MCBE-AI-Agent-v2.8.0.mcaddon", "MCBE-AI-Agent-2.8.0-src.zip", "notes.md"):
        (assets / name).write_text(name)
    (tmp_path / "git").write_text(
        '#!/bin/bash\nprintf "tag_object refs/tags/v2.8.0\\ncommit refs/tags/v2.8.0^{}\\n"\n',
    )
    (tmp_path / "gh").write_text(
        """#!/bin/bash
set -euo pipefail
case "$*" in
  "api --paginate "*)
    if [[ "$SCENARIO" == public ]]; then printf '1\\tfalse\\n'
    elif [[ "$SCENARIO" != new || -f draft-created ]]; then printf '1\\ttrue\\n'; fi ;;
  "api --method POST repos/example/project/releases "*)
    [[ "$*" == *"tag_name=v2.8.0"* && "$*" == *"target_commitish=commit"* && "$*" == *"draft=true"* ]]
    [[ "${@: -2}" == "--jq .id" ]]
    [[ ! -f draft-created ]]
    touch draft-created
    echo create >> calls
    echo 1 ;;
  "release upload "*) echo upload >> calls ;;
  "api --method PATCH "*) echo publish >> calls ;;
  "api repos/example/project/releases/1")
    cd dist/release
    a=$(sha256sum *.mcaddon)
    z=$(sha256sum *-src.zip)
    if [[ "$SCENARIO" == bad ]]; then z="mismatch"; fi
    jq -n --arg a "sha256:${a%% *}" --arg z "sha256:${z%% *}" '{
      id:1, draft:true, tag_name:"v2.8.0", assets:[
        {name:"MCBE-AI-Agent-v2.8.0.mcaddon", state:"uploaded", digest:$a},
        {name:"MCBE-AI-Agent-2.8.0-src.zip", state:"uploaded", digest:$z}
      ]
    }' ;;
  *) exit 1 ;;
esac
""",
    )
    for name in ("git", "gh"):
        (tmp_path / name).chmod(0o755)
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        GH_REPO="example/project",
        SCENARIO=scenario,
    )
    result = subprocess.run(
        ["bash", str(script), "v2.8.0", "commit"], cwd=tmp_path, env=env, check=False
    )
    assert (result.returncode == 0) == (scenario != "bad")
    calls = tmp_path / "calls"
    assert (calls.read_text().split() if calls.exists() else []) == expected.split()
