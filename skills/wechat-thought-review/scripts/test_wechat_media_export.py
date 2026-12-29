#!/usr/bin/env python3
"""Unit tests for wechat_media_export.py using 100% synthetic binary fixtures."""

from __future__ import annotations

import hashlib
import json
import pathlib
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import wechat_media_export as wmx


def _pkcs7_pad(data: bytes, block: int = 16) -> bytes:
    rem = block - (len(data) % block)
    return data + bytes([rem]) * rem


class TestWeChatMediaExport(unittest.TestCase):
    def test_legacy_xor_dat_decode(self) -> None:
        fake_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32 + b"\xff\xd9"
        xor_key = 0x5A
        enc = bytes(b ^ xor_key for b in fake_jpg)
        out, ext = wmx.decode_dat_bytes(enc)
        self.assertEqual(ext, ".jpg")
        self.assertEqual(out, fake_jpg)

    def test_v1_and_v2_dat_decode_and_kvcomm_derivation(self) -> None:
        aes_mod = wmx._import_aes()
        if aes_mod is None:
            self.skipTest("pycryptodome not installed")

        # Build synthetic JPEG payload: 1024B head + 64B mid + 100B tail
        head = b"\xff\xd8\xff\xe0" + b"A" * 1020
        mid = b"M" * 64
        tail = b"T" * 98 + b"\xff\xd9"
        orig = head + mid + tail

        # Test V1
        xk_v1 = 0x33
        ct_v1 = aes_mod.new(wmx.V1_KEY, aes_mod.MODE_ECB).encrypt(_pkcs7_pad(head))
        dat_v1 = wmx.SIG_V1 + struct.pack("<II", len(head), len(tail)) + bytes([xk_v1]) + ct_v1 + mid + bytes(b ^ xk_v1 for b in tail)
        out_v1, ext_v1 = wmx.decode_dat_bytes(dat_v1)
        self.assertEqual(ext_v1, ".jpg")
        self.assertEqual(out_v1, orig)

        # Test V2 with kvcomm monitordata_<uin>_* derivation
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            acc = root / "xwechat_files" / "wxid_demo12345_abcd"
            kv = root / "app_data" / "net" / "kvcomm"
            acc.mkdir(parents=True)
            kv.mkdir(parents=True)
            uin = 123456789
            (kv / f"monitordata_{uin}_1").write_bytes(b"")

            cands = wmx.derive_v2_image_keys_candidates(acc)
            self.assertGreaterEqual(len(cands), 1)
            ak = hashlib.md5(f"{uin}wxid_demo12345".encode()).hexdigest()[:16].encode("ascii")
            xk = uin & 0xFF
            ct_v2 = aes_mod.new(ak, aes_mod.MODE_ECB).encrypt(_pkcs7_pad(head))
            dat_v2 = wmx.SIG_V2 + struct.pack("<II", len(head), len(tail)) + b"\x01" + ct_v2 + mid + bytes(b ^ xk for b in tail)
            out_v2, ext_v2 = wmx.decode_dat_bytes(dat_v2, v2_key_candidates=cands)
            self.assertEqual(ext_v2, ".jpg")
            self.assertEqual(out_v2, orig)

    def test_wxgf_hevc_nal_extraction(self) -> None:
        nal1 = b"\x40\x01" + b"\x11" * 30
        nal2 = b"\x42\x01" + b"\x22" * 50
        fake_wxgf = b"wxgf\x13\x00\x02\x03" + struct.pack(">I", len(nal1)) + nal1 + struct.pack(">I", len(nal2)) + nal2
        annex = wmx.extract_wxgf_hevc_annexb(fake_wxgf)
        self.assertIsNotNone(annex)
        self.assertEqual(annex, b"\x00\x00\x00\x01" + nal1 + b"\x00\x00\x00\x01" + nal2)

    def test_silk_normalization(self) -> None:
        raw = b"#!SILK_V3abc"
        self.assertEqual(wmx.normalize_silk_bytes(raw), b"\x02#!SILK_V3abc")
        self.assertEqual(wmx.normalize_silk_bytes(b"\x02#!SILK_V3abc"), b"\x02#!SILK_V3abc")

    def test_multimodal_slices_and_timeline_html(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = pathlib.Path(td)
            raw_jsonl = out_dir / "raw_messages.jsonl"
            raw_jsonl.write_text(
                json.dumps(
                    {
                        "chat": "家人群",
                        "timestamp": "2026-10-01 09:00:00",
                        "month": "2026-10",
                        "sender": "我",
                        "account": "我",
                        "text": "这周末回家吃饭，提前买好菜。",
                        "is_media_only": False,
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            media = [
                {
                    "kind": "voice",
                    "chat": "家人群",
                    "timestamp": "2026-10-01 09:02:00",
                    "month": "2026-10",
                    "sender": "妈妈",
                    "duration_sec": 14,
                    "rel_path": "voices/demo.mp3",
                    "transcript": "回来带件厚外套，山里晚上降温了。",
                },
                {
                    "kind": "image",
                    "chat": "家人群",
                    "timestamp": "2026-10-01 09:05:00",
                    "month": "2026-10",
                    "sender": "我",
                    "rel_path": "images/demo.jpg",
                    "width": 1280,
                    "height": 2600,
                    "is_hd": True,
                    "ocr_confidence": 0.96,
                    "ocr_text": "高铁票 10月2日 08:30 发车 <script>alert(1)</script>",
                },
                {
                    "kind": "image",
                    "chat": "家人群",
                    "timestamp": "2026-10-01 09:06:00",
                    "month": "2026-10",
                    "sender": "我",
                    "rel_path": "images/thumb.jpg",
                    "width": 180,
                    "height": 102,
                    "is_hd": False,
                    "ocr_text": "",
                    "ocr_skipped_reason": "low_res_thumb",
                },
            ]
            info = wmx.build_multimodal_slices_and_timeline(out_dir, media, raw_jsonl, title="测试时间轴")
            self.assertEqual(info["counts"], {"text": 1, "voice": 1, "image": 2})
            slice_txt = (out_dir / "slices_multimodal" / "month_2026-10.txt").read_text(encoding="utf-8")
            self.assertIn("[语音 14s 转写] 回来带件厚外套", slice_txt)
            self.assertIn("[图片OCR] 高铁票", slice_txt)

            html_txt = (out_dir / "timeline.html").read_text(encoding="utf-8")
            self.assertIn("<audio controls", html_txt)
            self.assertIn("高清原图 · 1280×2600", html_txt)
            self.assertIn("置信度 96%", html_txt)
            self.assertIn("已自动跳过低清缩略图 OCR", html_txt)
            self.assertNotIn("<script>alert(1)</script>", html_txt)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_txt)

    def test_xor32_mask_key_recovery_and_c_scanner_compiles(self) -> None:
        fake_key = "a1b2c3d4e5f60718293a4b5c6d7e8f90" * 2
        fake_salt = "0123456789abcdef0123456789abcdef"
        plain = f"x'{fake_key}{fake_salt}'".encode("ascii")
        self.assertEqual(len(plain), 99)
        mask = bytes((i * 17 + 91) & 0xFF for i in range(32))
        masked = bytes(plain[j] ^ mask[j % 32] for j in range(99))
        self.assertEqual(wmx.recover_xor32_key_blob(masked, fake_salt), fake_key)
        # Wrong salt must reject cleanly
        self.assertIsNone(wmx.recover_xor32_key_blob(masked, "f" * 32))

        # On macOS with clang, verify embedded C scanner compiles with zero errors
        import platform, shutil, subprocess
        if platform.system() == "Darwin" and shutil.which("clang"):
            with tempfile.TemporaryDirectory() as td:
                src = pathlib.Path(td) / "scan.c"
                out = pathlib.Path(td) / "scan"
                src.write_text(wmx.MACOS_XOR32_SCANNER_C, encoding="utf-8")
                res = subprocess.run(["clang", "-O2", "-Wall", "-o", str(out), str(src)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
