"""Run the actual publish entry point against an offline, stateful GitHub stub."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "publish-release.sh"
COMMIT = "a" * 40
TAG = "v2.10.1"

FAKE_GH = r"""
import hashlib
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
path = Path(os.environ["FAKE_STATE"])
state = json.loads(path.read_text())
mode = state["mode"]
endpoint = "repos/example/project/releases"
state["calls"].append(args)
output = ""
if args[:2] == ["api", "--paginate"]:
    assert args[2] == endpoint + "?per_page=100"
    state["lookups"] += 1
    if state["created"]:
        if mode == "duplicate":
            output = "42\ttrue\n43\ttrue"
        elif mode == "different_id":
            output = "43\ttrue"
        elif mode != "never_visible" and (
            mode != "delayed" or state["lookups"] >= 4
        ):
            output = "42\ttrue"
    elif mode in {"draft", "bad_digest", "tag_moved", "stale_public"}:
        output = "42\ttrue"
    elif mode == "public":
        output = "42\tfalse"
elif args[:3] == ["release", "create", "v2.10.1"]:
    assert not state["created"]
    state["created"] = True
    output = "https://github.com/example/project/releases/tag/untagged-test"
elif args[:4] == ["api", "--method", "POST", endpoint]:
    assert not state["created"], "must not create a second draft"
    assert "tag_name=v2.10.1" in args and "target_commitish=" + "a" * 40 in args
    assert "draft=true" in args and args[-2:] == ["--jq", ".id"]
    state["created"] = True
    output = "42"
elif args == ["api", endpoint + "/42"]:
    assets = []
    for filename in state["uploaded"]:
        digest = hashlib.sha256(Path(filename).read_bytes()).hexdigest()
        assets.append({
            "name": Path(filename).name, "state": "uploaded",
            "digest": "sha256:" + ("bad" if mode == "bad_digest" else digest),
        })
    output = json.dumps({
        "id": 42, "tag_name": "v2.10.1", "draft": mode != "stale_public",
        "assets": assets,
    })
elif args[:3] == ["release", "upload", "v2.10.1"]:
    assert args[-1] == "--clobber" and len(args) == 6
    assert not state["uploaded"] and mode != "stale_public"
    state["uploaded"] = args[3:-1]
elif args[:4] == ["api", "--method", "PATCH", endpoint + "/42"]:
    assert "draft=false" in args and len(state["uploaded"]) == 2
    state["published"] = True
    output = "https://github.com/example/project/releases/tag/v2.10.1"
else:
    raise AssertionError(args)
path.write_text(json.dumps(state))
if output:
    print(output)
"""

FAKE_GIT = r"""
import json
import os
import sys
from pathlib import Path

assert sys.argv[1:] == ["ls-remote", "origin", "refs/tags/v2.10.1", "refs/tags/v2.10.1^{}"]
state = json.loads(Path(os.environ["FAKE_STATE"]).read_text())
sha = "b" if state["mode"] == "tag_moved" and state["uploaded"] else "a"
print(sha * 40 + "\trefs/tags/v2.10.1")
"""


class PublishReleaseTests(unittest.TestCase):
    def run_publish(self, mode):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            dist = root / "dist/release"
            dist.mkdir(parents=True)
            (dist / "MCBE-AI-Agent-v2.10.1.mcaddon").write_bytes(b"addon")
            (dist / "MCBE-AI-Agent-2.10.1-src.zip").write_bytes(b"source")
            (dist / "notes.md").write_text("release notes", encoding="utf-8")
            state_file = root / "state.json"
            state_file.write_text(json.dumps({
                "mode": mode, "calls": [], "lookups": 0, "created": False,
                "uploaded": [], "published": False,
            }))
            for name, content in (("gh", FAKE_GH), ("git", FAKE_GIT), ("sleep", "")):
                executable = root / name
                executable.write_text(f"#!{sys.executable}\n{content}", encoding="utf-8")
                executable.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                "GH_REPO": "example/project",
                "FAKE_STATE": str(state_file),
            }
            result = subprocess.run(
                ["bash", str(SCRIPT), TAG, COMMIT],
                cwd=root, env=env, capture_output=True, text=True, timeout=15,
                check=False,
            )
            return result, json.loads(state_file.read_text())

    def test_new_draft_delayed_list_visibility(self):
        result, state = self.run_publish("delayed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(state["lookups"], 4)
        self.assertEqual(sum(call[:3] == ["api", "--method", "POST"] for call in state["calls"]), 1)
        self.assertTrue(state["created"])
        self.assertTrue(state["published"])
        self.assertIn("Waiting for release 42", result.stderr)

    def test_existing_draft_is_reused(self):
        result, state = self.run_publish("draft")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(state["created"])
        self.assertTrue(state["published"])

    def test_public_release_untouched(self):
        result, state = self.run_publish("public")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(state["calls"]), 1)
        self.assertFalse(state["published"])
        self.assertFalse(state["uploaded"])

    def test_retry_limit_leaves_draft_untouched(self):
        result, state = self.run_publish("never_visible")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state["lookups"], 8)
        self.assertTrue(state["created"])
        self.assertFalse(state["uploaded"])
        self.assertFalse(state["published"])
        self.assertIn("bounded retries", result.stderr)

    def test_duplicate_or_wrong_id_stops_before_upload(self):
        for mode in ("duplicate", "different_id"):
            with self.subTest(mode=mode):
                result, state = self.run_publish(mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(state["uploaded"])
                self.assertFalse(state["published"])

    def test_stale_draft_listing_does_not_overwrite_public_assets(self):
        result, state = self.run_publish("stale_public")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(state["uploaded"])
        self.assertFalse(state["published"])

    def test_asset_digest_mismatch_stops_publication(self):
        result, state = self.run_publish("bad_digest")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(state["uploaded"]), 2)
        self.assertFalse(state["published"])

    def test_tag_moved_after_upload_stops_publication(self):
        result, state = self.run_publish("tag_moved")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no longer points", result.stderr)
        self.assertFalse(state["published"])


if __name__ == "__main__":
    unittest.main()
