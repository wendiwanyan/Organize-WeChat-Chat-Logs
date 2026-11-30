import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from wechat_weekly.importer import (UTC, choose_timezone, make_window, parse_timestamp,
                                    prepare_export, read_bundle, validate_bundle)


class ImporterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.zone = ZoneInfo("America/Los_Angeles")
        self.start, self.end = make_window(zone=self.zone, now="2026-11-29T12:00:00-08:00")

    def prepare(self, payload, assume=False):
        path = self.root / "input.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return prepare_export(path, zone=self.zone, start=self.start, end=self.end, assume_filehelper=assume)

    def row(self, **changes):
        row = {"id": "wx001", "timestamp": "2026-11-25T12:00:00-08:00", "text": "想法", "conversation": "filehelper"}
        row.update(changes)
        return row

    def test_rolling_window_is_168_hours_even_across_dst(self):
        start, end = make_window(zone=self.zone, now="2026-11-03T12:00:00-08:00")
        self.assertEqual((end.astimezone(UTC) - start.astimezone(UTC)).total_seconds(), 168 * 3600)

    def test_half_open_boundaries_and_other_chat_filtering(self):
        data = self.prepare([self.row(id="begin", timestamp=self.start.isoformat()),
                             self.row(id="end", timestamp=self.end.isoformat()),
                             self.row(id="old", timestamp="2026-11-01T09:00:00-08:00"),
                             self.row(id="future", timestamp="2026-12-01T09:00:00-08:00"),
                             self.row(id="other", conversation="friend", timestamp="not-even-a-time")])
        self.assertEqual([m["id"] for m in data["messages"]], ["begin"])
        self.assertEqual(data["stats"]["outside_window"], 3)
        self.assertEqual(data["stats"]["other_conversations"], 1)
        self.assertNotIn("not-even-a-time", json.dumps(data))

    def test_unscoped_input_requires_explicit_assertion(self):
        row = self.row()
        del row["conversation"]
        with self.assertRaisesRegex(ValueError, "assume-filehelper"):
            self.prepare([row])
        self.assertEqual(self.prepare([row], assume=True)["stats"]["selected"], 1)

    def test_assume_does_not_override_other_conversation(self):
        self.assertEqual(self.prepare([self.row(conversation="friend")], assume=True)["messages"], [])

    def test_parent_scope_and_conflicting_row_scope(self):
        row = self.row()
        del row["conversation"]
        data = self.prepare({"conversation": "文件传输助手", "messages": [row, self.row(id="x", talker="friend")]})
        self.assertEqual(data["stats"]["selected"], 1)
        with self.assertRaises(ValueError):
            self.prepare({"conversation": "friend", "messages": [self.row()]}, assume=True)

    def test_duplicate_and_conflicting_ids(self):
        data = self.prepare([self.row(), self.row()])
        self.assertEqual(data["stats"]["duplicates"], 1)
        with self.assertRaisesRegex(ValueError, "ID"):
            self.prepare([self.row(), self.row(text="不同内容")])

    def test_stable_generated_ids_and_original_id(self):
        row = self.row(id="原始:消息")
        first = self.prepare([row])
        second = self.prepare([row])
        self.assertEqual(first["messages"][0]["id"], second["messages"][0]["id"])
        self.assertEqual(first["messages"][0]["source"]["original_id"], "原始:消息")
        del row["id"]
        self.assertTrue(self.prepare([row])["messages"][0]["id"].startswith("wx-"))

    def test_url_extraction_and_no_network_or_attachment_access(self):
        data = self.prepare([self.row(text="看看 https://example.invalid/a。", attachments=[{"path": "/private/not-readable.png"}])])
        self.assertEqual(data["messages"][0]["links"], ["https://example.invalid/a"])
        self.assertEqual(data["messages"][0]["attachments"][0]["path"], "/private/not-readable.png")

    def test_explicit_urls_are_not_modified_and_prose_brackets_are_balanced(self):
        urls = ["https://example.invalid/path_(topic)", "https://example.invalid/a?x=wow!", "https://example.invalid/a?x=end;"]
        data = self.prepare([self.row(links=urls, text="另看 (https://example.invalid/keep_(topic)).")])
        self.assertEqual(data["messages"][0]["links"][:3], urls)
        self.assertIn("https://example.invalid/keep_(topic)", data["messages"][0]["links"])

    def test_repeated_messages_without_source_ids_are_not_deduplicated(self):
        row = self.row()
        del row["id"]
        data = self.prepare([row, row])
        self.assertEqual(data["stats"]["selected"], 2)
        self.assertEqual(data["stats"]["duplicates"], 0)
        self.assertNotEqual(data["messages"][0]["id"], data["messages"][1]["id"])

    def test_time_parser_iso_epoch_seconds_milliseconds(self):
        expected = parse_timestamp("2026-11-25T20:00:00Z", self.zone)
        self.assertEqual(expected, parse_timestamp(str(int(expected.timestamp())), self.zone))
        self.assertEqual(expected, parse_timestamp(int(expected.timestamp() * 1000), self.zone))
        self.assertEqual(expected, parse_timestamp("2026-11-25 12:00:00", self.zone))

    def test_dst_ambiguous_and_nonexistent_naive_times_rejected(self):
        for stamp in ("2026-11-01T01:30:00", "2026-03-08T02:30:00"):
            with self.assertRaises(ValueError):
                parse_timestamp(stamp, self.zone)
        self.assertIsNotNone(parse_timestamp("2026-11-01T01:30:00-07:00", self.zone))

    def test_bad_time_fails_instead_of_silent_data_loss(self):
        for value in (None, "昨天", True, "nan", "2026-99-01"):
            with self.assertRaises(ValueError):
                self.prepare([self.row(timestamp=value)])

    def test_explicit_window_and_bad_parameters(self):
        start, end = make_window(zone=self.zone, start="2026-11-01", end="2026-11-08")
        self.assertEqual(start.day, 1)
        self.assertEqual(end.day, 8)
        for kwargs in ({"start": "2026-11-01"}, {"days": 0}, {"days": 500}, {"start": "2026-11-08", "end": "2026-11-01"}):
            with self.assertRaises(ValueError):
                make_window(zone=self.zone, **kwargs)
        with self.assertRaises(ValueError):
            choose_timezone("not-a-zone")

    def test_generic_csv_bom_multiline_quoted_content(self):
        path = self.root / "input.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["conversation", "timestamp", "text"])
            writer.writeheader()
            writer.writerow({"conversation": "filehelper", "timestamp": "2026-11-25T12:00:00-08:00", "text": '含逗号,含"引号"\n第二行'})
        data = prepare_export(path, zone=self.zone, start=self.start, end=self.end)
        self.assertEqual(data["messages"][0]["text"], '含逗号,含"引号"\n第二行')
        self.assertEqual(data["messages"][0]["source"]["row"], 2)

    def test_malformed_csv_is_rejected(self):
        path = self.root / "bad.csv"
        for raw in ('timestamp,text,text\n2026-11-25,a,b\n',
                    'timestamp,text\n2026-11-25,a,extra\n',
                    'timestamp,text\n2026-11-25\n',
                    'timestamp,text\n2026-11-25,"unclosed'):
            path.write_text(raw, encoding="utf-8")
            with self.assertRaises((ValueError, csv.Error)):
                prepare_export(path, zone=self.zone, start=self.start, end=self.end, assume_filehelper=True)

    def test_native_csv_date_plus_time_and_loss_warnings(self):
        path = Path(__file__).resolve().parents[1] / "examples/exporter.csv"
        with self.assertRaises(ValueError):
            prepare_export(path, zone=self.zone, start=self.start, end=self.end)
        data = prepare_export(path, zone=self.zone, start=self.start, end=self.end, assume_filehelper=True)
        self.assertEqual(data["source_format"], "qwe11223-csv")
        self.assertEqual(data["stats"]["selected"], 3)
        self.assertEqual(data["messages"][1]["links"], [])
        self.assertEqual(data["messages"][2]["attachments"], [])
        self.assertIn("发送者", data["messages"][0]["source"]["exported_fields"])
        self.assertIn("URL", "".join(data["warnings"]))
        self.assertIn("v3", "".join(data["warnings"]))

    def test_native_csv_extra_scope_is_not_discarded_by_adapter(self):
        path = self.root / "scoped.csv"
        fields = ["日期", "时间", "发送者", "是否本人", "类型", "内容", "语音转写", "媒体文件", "conversation"]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(fields)
            for chat in ("friend", "filehelper"):
                writer.writerow(["2026-11-25", "12:00:00", "我", "是", "文本", chat, "", "", chat])
        data = prepare_export(path, zone=self.zone, start=self.start, end=self.end, assume_filehelper=True)
        self.assertEqual(data["stats"]["selected"], 1)
        self.assertEqual(data["stats"]["other_conversations"], 1)
        self.assertEqual(data["messages"][0]["text"], "filehelper")

    def test_native_csv_same_second_and_content_retains_all_source_rows(self):
        path = self.root / "repeated.csv"
        fields = ["日期", "时间", "发送者", "是否本人", "类型", "内容", "语音转写", "媒体文件"]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(fields)
            for sender, direction in (("甲", "是"), ("乙", "否"), ("甲", "是")):
                writer.writerow(["2026-11-25", "12:00:00", sender, direction, "文本", "相同文字", "", ""])
        data = prepare_export(path, zone=self.zone, start=self.start, end=self.end, assume_filehelper=True)
        self.assertEqual(data["stats"]["selected"], 3)
        self.assertEqual(data["stats"]["duplicates"], 0)
        self.assertEqual(len({m["id"] for m in data["messages"]}), 3)
        self.assertEqual([m["source"]["exported_fields"]["发送者"] for m in data["messages"]], ["甲", "乙", "甲"])

    def test_bad_shapes_and_attachment_metadata(self):
        for value in (None, {}, [None], [self.row(attachments="not json")], [self.row(text=42)], [self.row(links=[1])]):
            with self.assertRaises(ValueError):
                self.prepare(value)

    def test_prepared_bundle_is_validated_again(self):
        data = self.prepare([self.row()])
        self.assertIs(validate_bundle(data), data)
        path = self.root / "prepared.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(read_bundle(path), data)
        for mutate in (lambda d: d.update(conversation="friend"),
                       lambda d: d["messages"].append(dict(d["messages"][0])),
                       lambda d: d["messages"][0].update(timestamp="2027-01-01"),
                       lambda d: d["messages"][0].update(id="unsafe\nID")):
            item = json.loads(json.dumps(data))
            mutate(item)
            with self.assertRaises(ValueError):
                validate_bundle(item)

    def test_missing_and_oversize_files(self):
        with self.assertRaises(ValueError):
            prepare_export(self.root / "missing.json", zone=self.zone, start=self.start, end=self.end)
        path = self.root / "big.json"
        path.write_text("[]")
        with patch("wechat_weekly.importer.MAX_INPUT_BYTES", 1):
            with self.assertRaises(ValueError):
                prepare_export(path, zone=self.zone, start=self.start, end=self.end)


if __name__ == "__main__":
    unittest.main()
