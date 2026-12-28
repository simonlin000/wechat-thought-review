#!/usr/bin/env python3
"""Unit tests for wechat_mirror_extract.py using synthetic fixture data only."""

from __future__ import annotations

import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import wechat_mirror_extract as wme


class TestWeChatMirrorExtract(unittest.TestCase):
    def test_parse_cli_message_str_multiline_and_pseudo_filter(self) -> None:
        item = "[2026-07-15 23:41] Alice: 第一行思考\n第二行补充说明"
        parsed = wme.parse_wechat_cli_message_item(item)
        self.assertIsNotNone(parsed)
        ts, sender, text = parsed  # type: ignore[misc]
        self.assertEqual(ts, "2026-07-15 23:41")
        self.assertEqual(sender, "Alice")
        self.assertIn("第二行补充说明", text)

        pat_item = '[2026-07-15 23:42] [链接/文件] "Bob" 拍了拍 "Alice": '
        self.assertIsNone(wme.parse_wechat_cli_message_item(pat_item))

        sys_item = "[2026-07-15 23:43] [系统]: 某人加入了群聊"
        self.assertIsNone(wme.parse_wechat_cli_message_item(sys_item))

    def test_parse_cli_message_dict_compat(self) -> None:
        item = {
            "time": "2026-08-01 01:15:30",
            "sender_name": "AliceAlt",
            "content": "半夜复盘一下这周的节奏问题",
        }
        parsed = wme.parse_wechat_cli_message_item(item)
        self.assertEqual(parsed, ("2026-08-01 01:15:30", "AliceAlt", "半夜复盘一下这周的节奏问题"))

    def test_account_matching_main_alt_and_self_guard(self) -> None:
        specs = wme.parse_account_specs(["main=Alice,我", "alt=小号A"])
        self.assertEqual(wme.match_account("Alice (产品)", specs), "main")
        self.assertEqual(wme.match_account("我", specs), "main")
        # Ensure "我" does not falsely match unrelated nickname containing the character "我"
        self.assertIsNone(wme.match_account("我是路人甲", specs))
        self.assertEqual(wme.match_account("小号A测试", specs), "alt")

    def test_build_records_dedup_quant_and_slices(self) -> None:
        specs = wme.parse_account_specs(["main=Alice,我", "alt=AliceAlt"])
        raw_items = [
            # Duplicate should collapse
            ("group_main", "2026-07-10 09:00", "Alice", "今天开始认真记录项目复盘，想把核心工具链整理清楚，不然每天都在重复踩坑。"),
            ("group_main", "2026-07-10 09:00", "Alice", "今天开始认真记录项目复盘，想把核心工具链整理清楚，不然每天都在重复踩坑。"),
            # Media only
            ("group_main", "2026-07-10 09:05", "Alice", "[图片] (size=12345)"),
            # Late-night short reflection (14 chars, contains signal word "焦虑")
            ("group_side", "2026-07-11 02:30", "AliceAlt", "最近还是有点焦虑，熬夜太多了"),
            # Short filler should be excluded from high-signal slice
            ("group_side", "2026-07-11 02:31", "AliceAlt", "哈哈哈好的"),
            # Next month long message
            ("group_main", "2026-08-03 14:20", "我", "八月决定放弃分散精力，把写作输出和自动化脚本做成一套可复用流程，少折腾新名词。"),
            # Unrelated sender ignored
            ("group_main", "2026-08-03 14:25", "Bob", "完全无关的人的发言"),
        ]
        records = wme.build_records(raw_items, account_specs=specs)
        self.assertEqual(len(records), 5)

        summary = wme.compute_quantitative_summary(records, themes=wme.DEFAULT_THEMES, long_threshold=30)
        self.assertEqual(summary["total_messages"], 5)
        self.assertEqual(summary["observed_span"]["first_timestamp"], "2026-07-10 09:00")
        self.assertEqual(summary["observed_span"]["last_timestamp"], "2026-08-03 14:20")
        self.assertEqual(summary["overall"]["pure_text"], 4)
        self.assertEqual(summary["overall"]["long_messages"], 2)
        self.assertEqual(summary["overall"]["late_night_0_5"], 2)
        self.assertEqual(summary["accounts"]["main"]["total"], 3)
        self.assertEqual(summary["accounts"]["alt"]["total"], 2)
        self.assertGreaterEqual(summary["themes_by_month"]["2026-07"]["reflection_values"], 1)
        self.assertGreaterEqual(summary["themes_by_month"]["2026-08"]["creation_output"], 1)

        with tempfile.TemporaryDirectory() as td:
            out_dir = pathlib.Path(td) / "review_out"
            manifest = wme.write_outputs(out_dir, records, themes=wme.DEFAULT_THEMES, warnings=[])
            self.assertEqual(manifest["total_records"], 5)
            self.assertTrue((out_dir / ".gitignore").exists())
            self.assertTrue((out_dir / "raw_messages.jsonl").exists())
            self.assertTrue((out_dir / "quant_summary.md").exists())
            jul_slice = (out_dir / "slices" / "month_2026-07.txt").read_text(encoding="utf-8")
            self.assertIn("今天开始认真记录项目复盘", jul_slice)
            self.assertIn("最近还是有点焦虑", jul_slice)
            self.assertNotIn("哈哈哈好的", jul_slice)
            self.assertNotIn("[图片]", jul_slice)

    def test_setup_mirror_home_permissions_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src_cli = root / "src_cli"
            src_cli.mkdir()
            (src_cli / "all_keys.json").write_text('{"dummy": "not_a_real_key"}\n', encoding="utf-8")
            mirror_root = root / "mirror"

            db_mirror, mirror_home, cfg_path = wme.setup_mirror_home(src_cli, mirror_root)
            self.assertTrue(db_mirror.exists())
            self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8"))["db_dir"], str(db_mirror))
            dst_keys = mirror_home / ".wechat-cli" / "all_keys.json"
            self.assertTrue(dst_keys.exists())
            if os.name == "posix":
                mode = stat.S_IMODE(dst_keys.stat().st_mode)
                self.assertEqual(mode, 0o600)

    def test_parse_txt_subcommand_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            sample_txt = root / "group_export.txt"
            sample_txt.write_text(
                "[2026-09-01 22:10] Alice: 其实最近发现把流程写成自动化工具比纯靠自律靠谱得多，哪怕花一天搭架子也值。\n"
                "[2026-09-01 22:12] Bob: 同意\n"
                "[2026-09-02 01:05] Alice: 熬夜写脚本虽然爽，但第二天上午效率掉一半，得改作息。\n",
                encoding="utf-8",
            )
            out_dir = root / "out"
            rc = wme.main(
                [
                    "parse-txt",
                    "--input",
                    f"demo_group={sample_txt}",
                    "--account",
                    "main=Alice",
                    "--output-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "quant_summary.json").read_text(encoding="utf-8"))["summary"]
            self.assertEqual(summary["total_messages"], 2)
            self.assertEqual(summary["overall"]["late_night_0_5"], 1)

    def test_one_on_one_relationship_chat_without_account_filter(self) -> None:
        raw_items = [
            ("partner_dm", "2026-10-01 23:40", "我", "最近觉得我们每次聊到周末安排都容易卡壳，其实我只是想提前商量好，别临时变卦。"),
            ("partner_dm", "2026-10-01 23:45", "对方", "嗯嗯好的，那下次提前说"),
            ("partner_dm", "2026-10-02 01:10", "我", "刚刚翻了一下记录，发现我半夜情绪上来就容易说重话，明天冷静再聊。"),
        ]
        records = wme.build_records(raw_items, account_specs=[])
        self.assertEqual(len(records), 3)
        summary = wme.compute_quantitative_summary(records, themes=wme.DEFAULT_THEMES, long_threshold=30)
        self.assertEqual(summary["accounts"]["我"]["total"], 2)
        self.assertEqual(summary["accounts"]["我"]["share_pct"], 66.7)
        self.assertEqual(summary["accounts"]["对方"]["total"], 1)
        self.assertEqual(summary["accounts"]["对方"]["share_pct"], 33.3)

    def test_iter_months_spans_year_boundary(self) -> None:
        windows = wme.iter_months("2025-11-15", "2026-02-10")
        self.assertEqual([w[0] for w in windows], ["2025-11", "2025-12", "2026-01", "2026-02"])
        self.assertEqual(windows[0][1], "2025-11-15 00:00:00")
        self.assertEqual(windows[-1][2], "2026-02-10 23:59:59")


if __name__ == "__main__":
    unittest.main()
