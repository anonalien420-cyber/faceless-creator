"""Unit tests for thumbnail upload, YouTube token setup helper,
and opt-in explainer auto-uploader.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from scripts import setup_youtube_token, upload_explainer
from src import analytics, config, upload

ROOT = Path(__file__).resolve().parents[1]


class ThumbnailUploadTests(unittest.TestCase):
    def test_plan_includes_thumbnail_only_when_provided(self):
        plain = upload.plan("v.mp4", "T", "D", "unlisted")
        self.assertNotIn("thumbnail", plain)
        with_thumb = upload.plan("v.mp4", "T", "D", "unlisted", thumbnail="thumb.png")
        self.assertEqual(with_thumb["thumbnail"], "thumb.png")

    def test_upload_thumbnail_skips_when_empty_or_missing(self):
        yt = mock.MagicMock()
        self.assertEqual(upload.upload_thumbnail(yt, "vid1", "")[0], "skipped")
        self.assertEqual(upload.upload_thumbnail(yt, "vid1", "/no/such/thumb.png")[0], "skipped")
        yt.thumbnails.assert_not_called()

    def test_upload_thumbnail_succeeds_and_fails_soft(self):
        with tempfile.TemporaryDirectory() as temp:
            thumb = os.path.join(temp, "cover.png")
            Path(thumb).write_bytes(b"png")
            yt = mock.MagicMock()
            status, detail = upload.upload_thumbnail(yt, "vid1", thumb, media_cls=lambda p: p)
            self.assertEqual(status, "uploaded")
            self.assertEqual(detail, thumb)
            yt.thumbnails.return_value.set.assert_called_once_with(
                videoId="vid1", media_body=thumb,
            )

            yt.thumbnails.return_value.set.side_effect = RuntimeError("not verified")
            status, detail = upload.upload_thumbnail(yt, "vid1", thumb, media_cls=lambda p: p)
            self.assertEqual(status, "failed")
            self.assertIn("not verified", detail)


class SetupTokenHelperTests(unittest.TestCase):
    def test_scopes_cover_upload_readonly_and_analytics(self):
        self.assertIn("https://www.googleapis.com/auth/youtube.upload", setup_youtube_token.SCOPES)
        self.assertIn("https://www.googleapis.com/auth/youtube.readonly", setup_youtube_token.SCOPES)
        self.assertIn(
            "https://www.googleapis.com/auth/youtube-analytics.readonly",
            setup_youtube_token.SCOPES,
        )

    def test_missing_client_secrets_fails_loudly(self):
        with self.assertRaisesRegex(SystemExit, "not found"):
            setup_youtube_token.generate_token("/no/such/client_secrets.json", "/tmp/t.json")

    def test_push_github_secret_invokes_gh_without_exposing_token(self):
        with tempfile.TemporaryDirectory() as temp:
            token_path = os.path.join(temp, "token.json")
            Path(token_path).write_text('{"refresh_token":"secret"}', encoding="utf-8")
            with mock.patch("shutil.which", return_value="/usr/bin/gh"), \
                 mock.patch("subprocess.run") as run_mock:
                run_mock.return_value.returncode = 0
                setup_youtube_token.push_github_secret(token_path, repo="o/r")
                args, kwargs = run_mock.call_args
                self.assertEqual(args[0], ["gh", "secret", "set", "YT_TOKEN", "-R", "o/r"])
                self.assertIsNotNone(kwargs.get("stdin"))


class UploadExplainerTests(unittest.TestCase):
    def _make_episode(self, root, approved=False):
        ep_dir = os.path.join(root, "episodes", "ep1")
        out_dir = os.path.join(root, "data", "explainer", "ep1")
        os.makedirs(ep_dir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)
        video_path = os.path.join(out_dir, "ep1.mp4")
        Path(video_path).write_bytes(b"fake mp4")
        episode_doc = {
            "id": "ep1",
            "topic": "Antikythera mechanism",
            "explainer": {
                "title": "The Antikythera Mechanism",
                "format": "long",
                "scenes": [{"id": "s1", "visual": {"ai_generated": True}}],
            },
        }
        Path(os.path.join(ep_dir, "episode.json")).write_text(
            json.dumps(episode_doc), encoding="utf-8",
        )
        Path(os.path.join(out_dir, "explainer_report.json")).write_text(
            json.dumps({"video": video_path, "format": "long"}), encoding="utf-8",
        )
        Path(os.path.join(out_dir, "description.md")).write_text(
            "Description body", encoding="utf-8",
        )
        if approved:
            Path(os.path.join(ep_dir, "approval.json")).write_text(
                json.dumps({"approved": True}), encoding="utf-8",
            )
        return ep_dir, out_dir, episode_doc, {"video": video_path, "format": "long"}

    def test_build_upload_args_sets_peak_synthetic_and_thumbnail(self):
        with tempfile.TemporaryDirectory() as temp:
            ep_dir, out_dir, ep_doc, report = self._make_episode(temp)
            thumb = os.path.join(out_dir, "cover.jpg")
            Path(thumb).write_bytes(b"jpg")
            args = upload_explainer.build_upload_args(ep_dir, out_dir, ep_doc, report)
            self.assertIn("--publish-at-peak", args)
            self.assertIn("--contains-synthetic", args)
            self.assertIn("--thumbnail", args)
            self.assertEqual(args[args.index("--thumbnail") + 1], thumb)
            self.assertEqual(args[args.index("--episode-dir") + 1], ep_dir)

    def test_skips_cleanly_without_upload_enabled_token_or_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            ep_dir, out_dir, _ep_doc, _report = self._make_episode(temp)
            with mock.patch.dict(os.environ, {"UPLOAD_ENABLED": "", "YT_TOKEN": ""}, clear=False):
                self.assertEqual(upload_explainer.main(["--episode", ep_dir, "--out", out_dir]), 0)
            res = json.loads(Path(os.path.join(out_dir, "upload_result.json")).read_text())
            self.assertEqual(res["status"], "skipped")
            self.assertIn("UPLOAD_ENABLED", res["detail"])

            with mock.patch.dict(os.environ, {"UPLOAD_ENABLED": "true", "YT_TOKEN": ""}, clear=False):
                prev = os.getcwd()
                os.chdir(temp)
                try:
                    self.assertEqual(
                        upload_explainer.main(["--episode", ep_dir, "--out", out_dir]), 0,
                    )
                finally:
                    os.chdir(prev)
            res = json.loads(Path(os.path.join(out_dir, "upload_result.json")).read_text())
            self.assertIn("YT_TOKEN", res["detail"])

            with mock.patch.dict(
                os.environ, {"UPLOAD_ENABLED": "true", "YT_TOKEN": "{}"}, clear=False,
            ):
                self.assertEqual(upload_explainer.main(["--episode", ep_dir, "--out", out_dir]), 0)
            res = json.loads(Path(os.path.join(out_dir, "upload_result.json")).read_text())
            self.assertIn("approval.json", res["detail"])

    def test_invokes_upload_when_all_gates_present(self):
        with tempfile.TemporaryDirectory() as temp:
            ep_dir, out_dir, _ep_doc, _report = self._make_episode(temp, approved=True)
            with mock.patch.dict(
                os.environ, {"UPLOAD_ENABLED": "true", "YT_TOKEN": "{}"}, clear=False,
            ), mock.patch.object(upload_explainer, "upload_main", return_value=0) as m:
                self.assertEqual(upload_explainer.main(["--episode", ep_dir, "--out", out_dir]), 0)
                m.assert_called_once()
            res = json.loads(Path(os.path.join(out_dir, "upload_result.json")).read_text())
            self.assertEqual(res["status"], "uploaded")


class AnalyticsAndConfigTests(unittest.TestCase):
    def test_analytics_materializes_yt_token(self):
        with tempfile.TemporaryDirectory() as temp:
            prev = os.getcwd()
            os.chdir(temp)
            try:
                fake = json.dumps({"placeholder": "analytics-token"})
                with mock.patch.dict(os.environ, {"YT_TOKEN": fake}, clear=False):
                    self.assertIsNone(analytics._load_credentials())
                    self.assertTrue(os.path.exists("token.json"))
                    self.assertEqual(Path("token.json").read_text(encoding="utf-8"), fake)
            finally:
                os.chdir(prev)

    def test_config_enables_llm_tier_and_analytics(self):
        cfg = config.load_config(str(ROOT / "config.yaml"))
        self.assertEqual(cfg["research_llm_tier"], "api")
        self.assertTrue(cfg["analytics_enabled"])

    def test_daily_workflow_keeps_upload_opt_in_and_preserves_flag_check(self):
        text = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/upload_explainer.py", text)
        self.assertIn("vars.UPLOAD_ENABLED == 'true'", text)
        self.assertIn("upload_result.json", text)
        self.assertNotIn("--upload", text)


if __name__ == "__main__":
    unittest.main()
