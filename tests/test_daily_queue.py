"""Daily queue: post the approved file once, never twice, and disclose AI art."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from scripts import daily_queue, upload_explainer
from src.upload import file_sha256

ROOT = Path(__file__).resolve().parents[1]


class FakeGh:
    """In-memory GitHub release store behind daily_queue.gh."""

    def __init__(self):
        self.releases = {}

    def __call__(self, *args):
        _, action, tag, *rest = args
        fail = subprocess.CompletedProcess(args, 1, "", "release not found / asset exists")
        if action == "create":
            files = [a for a in rest[:3]]
            self.releases[tag] = {os.path.basename(f): Path(f).read_bytes() for f in files}
        elif tag not in self.releases:
            return fail
        elif action == "upload":
            name = os.path.basename(rest[0])
            if name in self.releases[tag]:
                return fail
            self.releases[tag][name] = Path(rest[0]).read_bytes()
        elif action == "download":
            for name, data in self.releases[tag].items():
                Path(rest[rest.index("--dir") + 1], name).write_bytes(data)
        elif action == "view":
            out = json.dumps({"assets": [{"name": n} for n in self.releases[tag]]})
            return subprocess.CompletedProcess(args, 0, out, "")
        return subprocess.CompletedProcess(args, 0, "", "")


class DailyQueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        previous = os.getcwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, previous)
        self.gh = FakeGh()
        env = {"UPLOAD_ENABLED": "true", "YT_TOKEN": "{}", "GITHUB_ENV": "env.txt"}
        for patch in (mock.patch.object(daily_queue, "gh", self.gh),
                      mock.patch.dict(os.environ, env)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("APPROVAL_FILE", None)

    def episode(self, name, *, approve=False, flags=True, preview=False):
        directory = Path("episodes", name)
        directory.mkdir(parents=True)
        doc = {"id": name, "audit": {"research_approved": flags, "script_approved": flags},
               "explainer": {"title": name, "format": "short", "scenes": [
                   {"visual": {"kind": "photo"},
                    "illustration": {"background": {"file": "b.png", "ai_generated": True}}}]}}
        (directory / "episode.json").write_text(json.dumps(doc))
        out = Path("render", name)
        out.mkdir(parents=True)
        (out / "x.mp4").write_bytes(name.encode())
        (out / "description.md").write_text("About " + name)
        (out / "explainer_report.json").write_text(json.dumps(
            {"video": str(out / "x.mp4"), "format": "short",
             "preview": preview, "human_approved": not preview}))
        if approve:
            daily_queue.approve(str(directory), str(out), "Owner")
        return str(directory)

    def queue(self, *names):
        Path("episodes/queue.txt").write_text("# comment\n" + "\n".join(names) + "\n")

    def select(self):
        Path("env.txt").write_text("")
        daily_queue.select()
        return dict(line.split("=", 1) for line in Path("env.txt").read_text().splitlines())

    def post(self, env, upload=0):
        effect = {"side_effect": upload} if isinstance(upload, Exception) else {"return_value": upload}
        with mock.patch.object(upload_explainer, "upload_main", **effect) as sent, \
                mock.patch.object(upload_explainer, "youtube_credentials"):
            rc = upload_explainer.main(
                ["--episode", env["EP_DIR"], "--out", env["EP_OUT"], "--record-release"])
        return rc, sent

    def test_posts_exact_approved_file_then_moves_to_the_next_episode(self):
        self.episode("one", approve=True)
        self.episode("two", approve=True)
        self.queue("one", "two")
        env = self.select()
        self.assertEqual((env["EP_DIR"], env["EP_APPROVED"]), ("episodes/one", "1"))
        rc, sent = self.post(env)
        self.assertEqual(rc, 0)
        args = sent.call_args.args[0]
        approval = json.loads(Path("episodes/one/approval.json").read_text())
        self.assertEqual(file_sha256(args[args.index("--video") + 1]), approval["mp4_sha256"])
        self.assertIn("--contains-synthetic", args)
        self.assertEqual(self.select()["EP_DIR"], "episodes/two")
        self.post(self.select())
        self.assertEqual(self.select(), {"EMPTY_QUEUE": "1"})

    def test_upload_that_dies_midway_is_never_repeated(self):
        self.episode("one", approve=True)
        self.queue("one")
        with self.assertRaises(RuntimeError):
            self.post(self.select(), upload=RuntimeError("connection lost"))
        self.assertEqual(self.select(), {"EMPTY_QUEUE": "1"})

    def test_bad_login_does_not_use_up_the_episode(self):
        self.episode("one", approve=True)
        self.queue("one")
        env = self.select()
        with mock.patch.object(upload_explainer, "youtube_credentials",
                               side_effect=SystemExit("expired")), self.assertRaises(SystemExit):
            upload_explainer.main(
                ["--episode", env["EP_DIR"], "--out", env["EP_OUT"], "--record-release"])
        self.assertEqual(self.select()["EP_DIR"], "episodes/one")

    def test_changed_file_is_refused_before_it_is_claimed(self):
        self.episode("one", approve=True)
        self.queue("one")
        self.gh.releases["episode-one"]["video.mp4"] = b"tampered"
        with self.assertRaises(SystemExit):
            self.post(self.select())
        self.assertNotIn("posting.json", self.gh.releases["episode-one"])

    def test_unapproved_episode_is_rendered_but_does_not_block_approved_ones(self):
        self.episode("draft")
        self.episode("ready", approve=True)
        self.queue("draft", "ready")
        self.assertEqual(self.select()["EP_DIR"], "episodes/ready")
        self.queue("draft")
        self.assertEqual(self.select()["EP_APPROVED"], "0")

    def test_github_error_stops_the_run(self):
        self.episode("one", approve=True)
        self.queue("one")
        self.gh.releases.clear()
        with self.assertRaises(SystemExit):
            self.select()

    def test_cannot_approve_preview_or_unreviewed_facts(self):
        for name, kwargs in (("a", {"preview": True}), ("b", {"flags": False})):
            with self.assertRaises(SystemExit):
                self.episode(name, approve=True, **kwargs)
        self.assertEqual(self.gh.releases, {})


class WorkflowTests(unittest.TestCase):
    def test_daily_renders_only_unapproved_and_records_posts(self):
        doc = yaml.safe_load((ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8"))
        steps = {s.get("name"): s for s in doc["jobs"]["build"]["steps"]}
        self.assertIn("EP_APPROVED == '0'", steps["Render episode for review"]["if"])
        upload = next(s for n, s in steps.items() if n and "YouTube (opt-in" in n)
        self.assertIn("--record-release", upload["run"])
        self.assertIn("EP_APPROVED == '1'", upload["if"])

    def test_language_model_install_does_not_depend_on_spacy_lookup(self):
        for name in ("daily.yml", "tests.yml"):
            text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            self.assertNotIn("spacy download", text)
            self.assertIn("en_core_web_sm-3.8.0-py3-none-any.whl", text)


if __name__ == "__main__":
    unittest.main()
