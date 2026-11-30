import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wechat_weekly.cli import main
from wechat_weekly.report import _safe_markdown, fence, render_report

ROOT = Path(__file__).resolve().parents[1]


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.prepared = self.root / "week.json"
        self.args = ["prepare", "--input", str(ROOT / "examples/messages.json"), "--output", str(self.prepared),
                     "--timezone", "America/Los_Angeles", "--now", "2026-11-29T12:00:00-08:00"]
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.addCleanup(patch.stopall)
        patch("sys.stdout", self.stdout).start()
        patch("sys.stderr", self.stderr).start()

    def prepare(self):
        self.assertEqual(main(self.args), 0)
        return json.loads(self.prepared.read_text(encoding="utf-8"))

    def test_prepare_example_filters_and_uses_private_file_mode(self):
        data = self.prepare()
        self.assertEqual(data["stats"]["selected"], 4)
        self.assertEqual(data["stats"]["outside_window"], 2)
        self.assertEqual(data["stats"]["other_conversations"], 1)
        self.assertEqual(self.prepared.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("demo-other", self.prepared.read_text())
        self.assertNotIn("demo-future", self.prepared.read_text())

    def test_all_new_output_directories_are_private(self):
        nested = self.root / "private-parent" / "private-child" / "week.json"
        args = self.args.copy()
        args[args.index("--output") + 1] = str(nested)
        self.assertEqual(main(args), 0)
        for path in (nested.parent, nested.parent.parent):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)

    def test_prepare_does_not_overwrite_existing_outputs(self):
        self.prepare()
        before = self.prepared.read_bytes()
        self.assertEqual(main(self.args), 2)
        self.assertEqual(self.prepared.read_bytes(), before)

    def test_output_cannot_overwrite_input_or_follow_dangling_symlink(self):
        source = self.root / "source.json"
        source.write_text("[]")
        self.assertEqual(main(["prepare", "--input", str(source), "--output", str(source)]), 2)
        link = self.root / "output.json"
        target = self.root / "nonexistent.json"
        link.symlink_to(target)
        self.assertEqual(main(["prepare", "--input", str(source), "--output", str(link)]), 2)
        self.assertFalse(target.exists())

    def test_preview_is_offline_and_labelled_not_model_output(self):
        self.prepare()
        output = self.root / "preview.md"
        with patch("wechat_weekly.ai.urllib.request.build_opener", side_effect=AssertionError("no network")):
            self.assertEqual(main(["preview", "--input", str(self.prepared), "--output", str(output)]), 0)
        text = output.read_text()
        self.assertIn("不是 AI 整理结果", text)
        self.assertIn("demo-001", text)
        self.assertIn("未做图片识别", text)
        self.assertNotIn("demo-other", text)

    def test_summarize_requires_upload_consent(self):
        self.prepare()
        output = self.root / "report.md"
        with patch("wechat_weekly.ai.summarize") as summarize:
            self.assertEqual(main(["summarize", "--input", str(self.prepared), "--output", str(output)]), 2)
        summarize.assert_not_called()
        self.assertFalse(output.exists())

    def test_mocked_summary_has_reference_links_and_evidence(self):
        self.prepare()
        output = self.root / "report.md"
        with patch.dict(os.environ, {"WECHAT_AI_BASE_URL": "https://example.invalid/v1", "WECHAT_AI_MODEL": "model", "WECHAT_AI_API_KEY": "fake-test-key"}), \
                patch("wechat_weekly.ai.summarize", return_value="## 主题整理\n按主题聚合想法。[引用:demo-001]") as summarize:
            self.assertEqual(main(["summarize", "--input", str(self.prepared), "--output", str(output), "--allow-upload"]), 0)
        text = output.read_text()
        self.assertIn("[引用:demo-001](#source-demo-001)", text)
        self.assertIn('id="source-demo-001"', text)
        self.assertIn("想做一个每周回顾工具", text)
        self.assertIn("fake-test-key", summarize.call_args.kwargs["api_key"])
        self.assertNotIn("fake-test-key", text + self.stdout.getvalue() + self.stderr.getvalue())
        self.assertFalse(summarize.call_args.kwargs["include_images"])

    def test_empty_window_never_calls_model(self):
        args = self.args.copy()
        args[args.index("--now") + 1] = "2030-01-01T12:00:00-08:00"
        self.assertEqual(main(args), 0)
        with patch("wechat_weekly.ai.summarize") as summarize:
            self.assertEqual(main(["summarize", "--input", str(self.prepared), "--output", str(self.root / "r.md"), "--allow-upload"]), 2)
        summarize.assert_not_called()

    def test_image_root_without_opt_in_rejected(self):
        self.prepare()
        with patch("wechat_weekly.ai.summarize") as summarize:
            self.assertEqual(main(["summarize", "--input", str(self.prepared), "--output", str(self.root / "r.md"), "--allow-upload", "--image-root", str(self.root)]), 2)
        summarize.assert_not_called()

    def test_missing_key_does_not_create_output(self):
        self.prepare()
        with patch.dict(os.environ, {}, clear=True), patch("wechat_weekly.ai.urllib.request.build_opener") as opener:
            self.assertEqual(main(["summarize", "--input", str(self.prepared), "--output", str(self.root / "r.md"), "--allow-upload"]), 2)
        opener.assert_not_called()
        self.assertFalse((self.root / "r.md").exists())

    def test_malformed_and_missing_input_errors_are_friendly(self):
        self.prepared.write_text("not JSON")
        self.assertEqual(main(["preview", "--input", str(self.prepared), "--output", str(self.root / "p.md")]), 2)
        self.assertNotIn("Traceback", self.stderr.getvalue())
        self.assertEqual(main(["prepare", "--input", str(self.root / "missing.csv"), "--output", str(self.root / "week2.json")]), 2)

    def test_unknown_references_are_flagged_and_not_linked(self):
        data = self.prepare()
        text = render_report(data, "两个结论。[引用:demo-001] [引用:invented]")
        self.assertIn("不存在的来源 ID", text)
        self.assertIn("[无效来源引用]", text)
        self.assertNotIn("#source-invented", text)
        self.assertIn("没有返回约定格式", render_report(data, "无来源的结论"))

    def test_model_html_and_remote_images_are_inert_but_links_survive(self):
        data = self.prepare()
        malicious = ('## 标题\n<img src="https://example.invalid/track">\n'
                     '![截图](https://example.invalid/pixel)\n![引用式][pic]\n'
                     '[pic]: https://example.invalid/remote\n'
                     '[普通链接](https://example.invalid/article) [引用:demo-001]')
        data["warnings"].append('<iframe src="https://example.invalid/warn"></iframe>')
        text = render_report(data, malicious)
        self.assertNotIn('<img src=', text)
        self.assertNotIn('<iframe src=', text)
        self.assertIn('&lt;img src=', text)
        self.assertIn('\\![截图]', text)
        self.assertIn('\\![引用式]', text)
        self.assertIn('[普通链接](https://example.invalid/article)', text)
        self.assertIn('[引用:demo-001](#source-demo-001)', text)
        # Every run of backslashes before an image bang must become odd length.
        for count in range(6):
            raw = "\\" * count + "![image](https://example.invalid/pixel)"
            safe = _safe_markdown(raw)
            prefix = safe.split("!", 1)[0]
            self.assertEqual(len(prefix) % 2, 1)

    def test_backticks_in_original_cannot_escape_evidence_fence(self):
        text = "正文\n```\n<script>example</script>\n````"
        self.assertTrue(fence(text).startswith("`````\n"))


if __name__ == "__main__":
    unittest.main()
