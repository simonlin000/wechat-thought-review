#!/usr/bin/env python3
"""WeChat Thought Review v2.0 — Multimodal Media Exporter (Images, Voices, OCR, ASR & Offline Timeline).

Capabilities:
1. Exact 1-to-1 Image Export from WeChat 4.x read-only mirrors:
   - Maps Msg XML `md5` / `packed_info_data` -> `hardlink.db (image_hardlink_info_v4)` -> `msg/attach/.../*.dat`.
   - Zero-memory-scan V2 `.dat` (`070856320807`) key derivation from local `app_data/net/kvcomm` (`key_<uin>_*` & `monitordata_<uin>_*`).
   - Full support for legacy XOR `.dat`, V1 `.dat` (`070856310807`), V2 `.dat`, AND native HD `wxgf` (HEVC NAL extraction -> ffmpeg) with automatic JPEG `_t.dat` thumbnail fallback.
2. Exact 1-to-1 Voice Export & Offline Transcription:
   - Decrypts mirrored `message/media_0.db` (+ WAL), matches `Msg.server_id == VoiceInfo.svr_id`, extracts raw SILK v3 blobs.
   - Decodes SILK -> WAV/MP3 via `pilk`, `silk-python`, or `silk_v3_decoder` + `ffmpeg`.
   - Optional local offline ASR via `coli asr` (SenseVoice) or `whisper`, merging `[语音 Xs 转写]` back into chronological review slices.
3. Zero-Cost Local Screenshot OCR (macOS Apple Vision):
   - Uses native macOS `Vision.framework` via Swift (zero pip deps, GPU-accelerated) to extract Chinese/English text from exported chat screenshots and merge `[图片OCR]` back into review slices.
4. Offline Interactive Memory Timeline (`timeline.html`):
   - Generates a warm editorial single-page local HTML viewer with inline audio players, lightbox image gallery, month jump, and sender/type filters.

Security & privacy invariants:
- NEVER modifies live WeChat `db_storage` or `msg/attach` directories (read-only access).
- NEVER prints, logs, or writes decryption keys, uin, or wxid secrets to stdout/reports.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html as html_mod
import json
import os
import pathlib
import platform
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

# Reuse mirror & timestamp helpers from sibling module
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import wechat_mirror_extract as wme  # noqa: E402

PAGE_SZ = 4096
SALT_SZ = 16
RESERVE_SZ = 80
SQLITE_HDR = b"SQLite format 3\x00"
WAL_HDR_SZ = 32
WAL_FRAME_HDR_SZ = 24

SIG_V1 = bytes.fromhex("070856310807")
SIG_V2 = bytes.fromhex("070856320807")
V1_KEY = hashlib.md5(b"0").hexdigest()[:16].encode("ascii")

IMAGE_MAGICS = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG", ".png"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"RIFF", ".webp"),
    (b"BM", ".bmp"),
    (b"wxgf", ".wxgf"),
)


def _import_aes():
    try:
        from Crypto.Cipher import AES  # type: ignore
        return AES
    except ImportError:
        try:
            from Cryptodome.Cipher import AES  # type: ignore
            return AES
        except ImportError:
            return None


def _import_zstd():
    try:
        import zstandard as zstd  # type: ignore
        return zstd.ZstdDecompressor()
    except ImportError:
        return None


def sniff_image_ext(data: bytes) -> str:
    for magic, ext in IMAGE_MAGICS:
        if data.startswith(magic):
            if ext == ".webp" and len(data) >= 12 and data[8:12] != b"WEBP":
                continue
            return ext
    return ".bin"


def decrypt_sqlcipher_page(aes_mod: Any, enc_key: bytes, page_data: bytes, pgno: int) -> bytes:
    iv = page_data[PAGE_SZ - RESERVE_SZ : PAGE_SZ - RESERVE_SZ + 16]
    if pgno == 1:
        dec = aes_mod.new(enc_key, aes_mod.MODE_CBC, iv).decrypt(page_data[SALT_SZ : PAGE_SZ - RESERVE_SZ])
        return SQLITE_HDR + dec + b"\x00" * RESERVE_SZ
    dec = aes_mod.new(enc_key, aes_mod.MODE_CBC, iv).decrypt(page_data[: PAGE_SZ - RESERVE_SZ])
    return dec + b"\x00" * RESERVE_SZ


def decrypt_sqlcipher_db(src: pathlib.Path, dst: pathlib.Path, key_hex: str) -> bool:
    """Decrypt SQLCipher 4 database (and its -wal companion if present) into `dst`."""
    aes_mod = _import_aes()
    if aes_mod is None or not src.exists():
        return False
    enc_key = bytes.fromhex(key_hex)
    size = src.stat().st_size
    if size < PAGE_SZ:
        return False
    pages = size // PAGE_SZ
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as fin, dst.open("wb") as fout:
        for pgno in range(1, pages + 1):
            page = fin.read(PAGE_SZ)
            if len(page) < PAGE_SZ:
                break
            fout.write(decrypt_sqlcipher_page(aes_mod, enc_key, page, pgno))

    wal = pathlib.Path(str(src) + "-wal")
    if wal.exists() and wal.stat().st_size > WAL_HDR_SZ:
        wsize = wal.stat().st_size
        with wal.open("rb") as wf, dst.open("r+b") as df:
            wh = wf.read(WAL_HDR_SZ)
            s1, s2 = struct.unpack(">II", wh[16:24])
            fsize = WAL_FRAME_HDR_SZ + PAGE_SZ
            while wf.tell() + fsize <= wsize:
                fh = wf.read(WAL_FRAME_HDR_SZ)
                pgno = struct.unpack(">I", fh[0:4])[0]
                fs1, fs2 = struct.unpack(">II", fh[8:16])
                ep = wf.read(PAGE_SZ)
                if 0 < pgno <= 1_000_000 and fs1 == s1 and fs2 == s2:
                    df.seek((pgno - 1) * PAGE_SZ)
                    df.write(decrypt_sqlcipher_page(aes_mod, enc_key, ep, pgno))
    return True


def _extract_key_hex(keys_dict: dict[str, Any], rel_name: str) -> str | None:
    """Lookup DB key by exact or normalized suffix without ever printing it."""
    norm = rel_name.replace("\\", "/").lower()
    for k, v in keys_dict.items():
        if k.replace("\\", "/").lower() == norm or k.replace("\\", "/").lower().endswith("/" + norm):
            if isinstance(v, dict):
                return v.get("enc_key") or v.get("key")
            if isinstance(v, str):
                return v
    return None


def derive_v2_image_keys_candidates(account_dir: pathlib.Path) -> list[tuple[bytes, int]]:
    """Derive candidate (aes_key_16b, xor_key_1b) pairs from local WeChat 4.x kvcomm metadata.

    Supports both `key_<uin>_*.statistic` and newer `monitordata_<uin>_*` naming conventions.
    Zero memory scanning, zero root privileges required.
    """
    folder_name = account_dir.name
    m_wx = re.match(r"^(wxid_[^_]+)", folder_name, re.IGNORECASE)
    wxid_cands = [m_wx.group(1), folder_name] if m_wx else [folder_name]

    # Locate kvcomm under <Documents>/app_data/net/kvcomm
    docs_dir = account_dir.parent.parent
    kv_candidates = [
        docs_dir / "app_data" / "net" / "kvcomm",
        account_dir.parent / "app_data" / "net" / "kvcomm",
        account_dir / "kvcomm",
    ]
    uins: list[int] = []
    seen_uins: set[int] = set()
    for kv_dir in kv_candidates:
        if not kv_dir.is_dir():
            continue
        for sf in sorted(kv_dir.iterdir()):
            if not sf.is_file():
                continue
            # Prefer explicit key_<uin>_*.statistic or monitordata_<uin>_*
            m1 = re.match(r"^(?:key|monitordata)_(\d{7,12})_", sf.name, re.IGNORECASE)
            nums = [m1.group(1)] if m1 else re.findall(r"(?<!\d)(\d{7,12})(?!\d)", sf.name)
            for num_s in nums:
                val = int(num_s)
                if val not in seen_uins:
                    seen_uins.add(val)
                    uins.append(val)

    pairs: list[tuple[bytes, int]] = []
    for uin in uins:
        xk = uin & 0xFF
        for wxid in wxid_cands:
            ak = hashlib.md5(f"{uin}{wxid}".encode("utf-8")).hexdigest()[:16].encode("ascii")
            pairs.append((ak, xk))
    return pairs


def decode_dat_bytes(
    data: bytes,
    v2_key_candidates: list[tuple[bytes, int]] | None = None,
) -> tuple[bytes | None, str]:
    """Decrypt legacy XOR, V1, or V2 WeChat `.dat` image bytes -> `(raw_image_bytes, ext)`.

    For V2 `.dat`, tests all candidate `(aes_key, xor_key)` pairs against known image magic headers
    (JPEG/PNG/GIF/WebP/BMP/wxgf). Note: AES region is `(aes_size // 16) * 16 + 16` (PKCS#7 padded block).
    """
    if len(data) < 16:
        return None, ".bin"

    # Already plain image?
    plain_ext = sniff_image_ext(data[:16])
    if plain_ext != ".bin":
        return data, plain_ext

    aes_mod = _import_aes()
    sig = data[:6]

    if sig == SIG_V1:
        if aes_mod is None:
            return None, ".bin"
        aes_size, xor_size = struct.unpack_from("<II", data, 6)
        hint_xk = data[14]
        body = data[15:]
        enc = min((aes_size // 16) * 16 + 16, len(body))
        if enc < 16:
            return None, ".bin"
        dec_head = aes_mod.new(V1_KEY, aes_mod.MODE_ECB).decrypt(body[:enc])[:aes_size]
        ext = sniff_image_ext(dec_head)
        if ext == ".bin":
            return None, ".bin"
        mid = min(max(len(body) - xor_size, enc), len(body))
        out = bytes(dec_head) + body[enc:mid] + bytes(b ^ hint_xk for b in body[mid:])
        return out, ext

    if sig == SIG_V2:
        if aes_mod is None or not v2_key_candidates:
            return None, ".bin"
        aes_size, xor_size = struct.unpack_from("<II", data, 6)
        body = data[15:]
        enc = min((aes_size // 16) * 16 + 16, len(body))
        if enc < 16:
            return None, ".bin"
        mid = min(max(len(body) - xor_size, enc), len(body))
        for ak, xk in v2_key_candidates:
            dec_head = aes_mod.new(ak, aes_mod.MODE_ECB).decrypt(body[:enc])[:aes_size]
            ext = sniff_image_ext(dec_head)
            if ext != ".bin":
                out = bytes(dec_head) + body[enc:mid] + bytes(b ^ xk for b in body[mid:])
                return out, ext
        return None, ".bin"

    # Legacy single-byte XOR fallback
    for k in range(256):
        head = bytes(b ^ k for b in data[:8])
        ext = sniff_image_ext(head)
        if ext != ".bin" and ext != ".wxgf":
            return bytes(b ^ k for b in data), ext
    return None, ".bin"


def extract_wxgf_hevc_annexb(wxgf_bytes: bytes) -> bytes | None:
    """Extract embedded HEVC NAL units from WeChat proprietary `wxgf` container as Annex-B stream."""
    if not wxgf_bytes.startswith(b"wxgf"):
        return None
    # Locate HEVC VPS NAL unit header `0x40 0x01` preceded by 4-byte big-endian length
    pos_vps = wxgf_bytes.find(b"\x40\x01")
    if pos_vps >= 4:
        off = pos_vps - 4
        annex = bytearray()
        while off + 4 <= len(wxgf_bytes):
            nlen = struct.unpack_from(">I", wxgf_bytes, off)[0]
            if nlen == 0 or off + 4 + nlen > len(wxgf_bytes):
                break
            annex += b"\x00\x00\x00\x01" + wxgf_bytes[off + 4 : off + 4 + nlen]
            off += 4 + nlen
        if len(annex) > 64:
            return bytes(annex)
    pos_sc = wxgf_bytes.find(b"\x00\x00\x00\x01")
    if pos_sc >= 0:
        return wxgf_bytes[pos_sc:]
    return None


def decode_wxgf_to_jpg(wxgf_bytes: bytes, out_jpg: pathlib.Path) -> bool:
    """Transcode WeChat HD `wxgf` image into standard JPEG via ffmpeg HEVC decoder."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    annex = extract_wxgf_hevc_annexb(wxgf_bytes)
    if not annex:
        return False
    with tempfile.TemporaryDirectory() as td:
        h265 = pathlib.Path(td) / "frame.h265"
        h265.write_bytes(annex)
        res = subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-f", "hevc", "-i", str(h265), "-frames:v", "1", "-q:v", "2", str(out_jpg)],
            capture_output=True,
            timeout=20,
        )
        return res.returncode == 0 and out_jpg.exists() and out_jpg.stat().st_size > 100


def normalize_silk_bytes(blob: bytes) -> bytes:
    """Normalize WeChat SILK v3 blob (keeps or strips leading 0x02 byte consistently for decoders)."""
    if blob.startswith(b"\x02#!SILK_V3"):
        return blob
    if blob.startswith(b"#!SILK_V3"):
        return b"\x02" + blob
    idx = blob.find(b"#!SILK_V3")
    if idx > 0:
        return b"\x02" + blob[idx:]
    return blob


def decode_silk_to_mp3(silk_path: pathlib.Path, mp3_path: pathlib.Path) -> tuple[bool, str]:
    """Convert a `.silk` voice file to playable `.mp3` using available local SILK decoder + ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "missing_ffmpeg"

    with tempfile.TemporaryDirectory() as td:
        pcm_path = pathlib.Path(td) / "voice.pcm"
        decoded_pcm = False

        # Strategy 1: pilk Python package
        try:
            import pilk  # type: ignore
            pilk.decode(str(silk_path), str(pcm_path))
            decoded_pcm = pcm_path.exists() and pcm_path.stat().st_size > 0
        except Exception:
            pass

        # Strategy 2: silk-python (pysilk)
        if not decoded_pcm:
            try:
                import pysilk  # type: ignore
                wav_tmp = pathlib.Path(td) / "voice.wav"
                raw = silk_path.read_bytes()
                if raw.startswith(b"\x02#!SILK_V3"):
                    raw = raw[1:]
                pcm = pysilk.decode(raw, sample_rate=24000)
                pcm_path.write_bytes(pcm)
                decoded_pcm = pcm_path.exists() and pcm_path.stat().st_size > 0
            except Exception:
                pass

        # Strategy 3: CLI silk_v3_decoder / decoder
        if not decoded_pcm:
            cli_dec = shutil.which("silk_v3_decoder") or shutil.which("decoder")
            if cli_dec:
                r = subprocess.run([cli_dec, str(silk_path), str(pcm_path)], capture_output=True, timeout=20)
                decoded_pcm = r.returncode == 0 and pcm_path.exists() and pcm_path.stat().st_size > 0

        if not decoded_pcm:
            return False, "missing_silk_decoder"

        res = subprocess.run(
            [
                ffmpeg, "-y", "-v", "error",
                "-f", "s16le", "-ar", "24000", "-ac", "1",
                "-i", str(pcm_path),
                "-codec:a", "libmp3lame", "-b:a", "64k",
                str(mp3_path),
            ],
            capture_output=True,
            timeout=30,
        )
        if res.returncode == 0 and mp3_path.exists() and mp3_path.stat().st_size > 100:
            return True, "ok"
        return False, "ffmpeg_encode_failed"


def transcribe_audio_offline(audio_path: pathlib.Path, engine: str = "auto") -> tuple[str | None, str]:
    """Transcribe a voice MP3/WAV locally using `coli asr` (SenseVoice) or `whisper`."""
    if engine == "none":
        return None, "disabled"

    coli = shutil.which("coli")
    whisper_bin = shutil.which("whisper")

    if engine in ("auto", "coli") and coli:
        res = subprocess.run(
            [coli, "asr", "--json", str(audio_path)],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if res.returncode == 0 and res.stdout.strip():
            raw_out = res.stdout.strip()
            try:
                payload = json.loads(raw_out)
                text = re.sub(r"\s+", " ", str(payload.get("text") or "")).strip()
                emo_raw = str(payload.get("emotion") or "").strip("<>| ").upper()
                if text:
                    if emo_raw and emo_raw not in ("NEUTRAL", "UNKNOWN", "EMO_UNKNOWN"):
                        return f"{text} [情绪:{emo_raw}]", "coli"
                    return text, "coli"
            except json.JSONDecodeError:
                text = re.sub(r"\s+", " ", raw_out).strip()
                if text:
                    return text, "coli"

    if engine in ("auto", "whisper") and whisper_bin:
        with tempfile.TemporaryDirectory() as td:
            res = subprocess.run(
                [
                    whisper_bin, str(audio_path),
                    "--language", "Chinese",
                    "--model", "base",
                    "--output_format", "txt",
                    "--output_dir", td,
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            txt_file = pathlib.Path(td) / f"{audio_path.stem}.txt"
            if res.returncode == 0 and txt_file.exists():
                text = re.sub(r"\s+", " ", txt_file.read_text(encoding="utf-8", errors="ignore")).strip()
                if text:
                    return text, "whisper"

    return None, "no_asr_engine"


SWIFT_VISION_OCR_SCRIPT = r"""
import Foundation
import Vision
import AppKit

let args = CommandLine.arguments
if args.count < 2 { exit(1) }
let manifestPath = args[1]
let minConf: Float = (args.count >= 3 ? Float(args[2]) : nil) ?? 0.55

guard let data = try? Data(contentsOf: URL(fileURLWithPath: manifestPath)),
      let paths = try? JSONSerialization.jsonObject(with: data) as? [String] else {
    exit(2)
}

func recognizeChunk(_ cgImg: CGImage, minConf: Float) -> [(String, Float)] {
    let req = VNRecognizeTextRequest()
    if #available(macOS 13.0, *) {
        req.revision = VNRecognizeTextRequestRevision3
    }
    req.recognitionLanguages = ["zh-Hans", "en-US"]
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
    do {
        try handler.perform([req])
        var out: [(String, Float)] = []
        for obs in (req.results ?? []) {
            if let cand = obs.topCandidates(1).first {
                let s = cand.string.trimmingCharacters(in: .whitespacesAndNewlines)
                if !s.isEmpty && cand.confidence >= minConf {
                    out.append((s, cand.confidence))
                }
            }
        }
        return out
    } catch {
        return []
    }
}

var results: [String: [String: Any]] = [:]
for p in paths {
    autoreleasepool {
        guard let img = NSImage(contentsOfFile: p),
              let cgImg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
            return
        }
        let w = cgImg.width
        let h = cgImg.height
        var pairs: [(String, Float)] = []

        // Auto vertical tiling for tall mobile screenshots (h > w * 2.2) so small Chinese fonts stay crisp
        if w > 0 && Double(h) > Double(w) * 2.2 {
            let tileH = max(800, Int(Double(w) * 1.6))
            let overlap = 180
            var y = 0
            var seenRecent: [String] = []
            while y < h {
                let ch = min(tileH, h - y)
                if let sub = cgImg.cropping(to: CGRect(x: 0, y: y, width: w, height: ch)) {
                    for item in recognizeChunk(sub, minConf: minConf) {
                        if !seenRecent.contains(item.0) {
                            pairs.append(item)
                            seenRecent.append(item.0)
                            if seenRecent.count > 12 { seenRecent.removeFirst() }
                        }
                    }
                }
                if y + ch >= h { break }
                y += max(200, tileH - overlap)
            }
        } else {
            pairs = recognizeChunk(cgImg, minConf: minConf)
        }

        let joined = pairs.map { $0.0 }.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if !joined.isEmpty {
            let avgConf = pairs.map { Double($0.1) }.reduce(0.0, +) / Double(max(1, pairs.count))
            results[p] = [
                "text": String(joined.prefix(1500)),
                "confidence": (avgConf * 1000.0).rounded() / 1000.0,
                "width": w,
                "height": h
            ]
        }
    }
}

if let outData = try? JSONSerialization.data(withJSONObject: results, options: []),
   let outStr = String(data: outData, encoding: .utf8) {
    print(outStr)
}
"""


def _read_image_size(path: pathlib.Path) -> tuple[int, int]:
    """Read (width, height) of an image cleanly using Pillow if available, else stdlib header parse."""
    try:
        from PIL import Image  # type: ignore
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:
        pass
    try:
        data = path.read_bytes()[:65536]
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            return struct.unpack(">II", data[16:24])
        if data.startswith(b"\xff\xd8"):
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    break
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):
                    h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                    return w, h
                seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
                if seg_len < 2:
                    break
                i += 2 + seg_len
    except Exception:
        pass
    return 0, 0


def run_batch_vision_ocr(image_paths: list[pathlib.Path], min_confidence: float = 0.55) -> dict[str, dict[str, Any]]:
    """Run macOS Apple Vision Revision3 Chinese/English OCR with tall-screenshot tiling & confidence filtering."""
    if not image_paths or platform.system() != "Darwin" or not shutil.which("swift"):
        return {}
    with tempfile.TemporaryDirectory() as td:
        tdp = pathlib.Path(td)
        swift_file = tdp / "ocr.swift"
        list_file = tdp / "images.json"
        swift_file.write_text(SWIFT_VISION_OCR_SCRIPT, encoding="utf-8")
        list_file.write_text(json.dumps([str(p) for p in image_paths], ensure_ascii=False), encoding="utf-8")
        res = subprocess.run(
            ["swift", str(swift_file), str(list_file), f"{min_confidence:.2f}"],
            capture_output=True,
            text=True,
            timeout=max(90, len(image_paths) * 4),
        )
        if res.returncode != 0 or not res.stdout.strip():
            return {}
        try:
            parsed = json.loads(res.stdout)
            out: dict[str, dict[str, Any]] = {}
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if isinstance(v, dict):
                        out[str(k)] = v
                    elif isinstance(v, str):
                        out[str(k)] = {"text": v, "confidence": 0.0}
            return out
        except json.JSONDecodeError:
            return {}


def _decompress_content(val: Any, ct: Any, zstd_dctx: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, (bytes, bytearray)):
        raw = bytes(val)
        if (ct == 4 or raw.startswith(b"\x28\xb5\x2f\xfd")) and zstd_dctx is not None:
            try:
                return zstd_dctx.decompress(raw).decode("utf-8", "ignore")
            except Exception:
                pass
        return raw.decode("utf-8", "ignore")
    return str(val)


def _load_contact_names(contact_db: pathlib.Path) -> dict[str, str]:
    names: dict[str, str] = {}
    if not contact_db.exists():
        return names
    con = sqlite3.connect(contact_db)
    try:
        for row in con.execute("SELECT username, remark, nick_name FROM contact"):
            uname, remark, nick = row[0], row[1] or "", row[2] or ""
            if uname:
                names[uname] = remark.strip() or nick.strip() or uname
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return names


def _build_hardlink_md5_map(hardlink_db: pathlib.Path) -> dict[str, list[str]]:
    """Map XML `md5` -> list of actual on-disk `.dat` stem names via `image_hardlink_info_v4`."""
    mapping: dict[str, list[str]] = defaultdict(list)
    if not hardlink_db.exists():
        return mapping
    con = sqlite3.connect(hardlink_db)
    try:
        for md5, fn in con.execute("SELECT md5, file_name FROM image_hardlink_info_v4"):
            if md5 and fn:
                stem = re.sub(r"(_h|_t)?\.dat$", "", str(fn))
                if stem and stem not in mapping[str(md5).lower()]:
                    mapping[str(md5).lower()].append(stem)
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return mapping


def _index_attach_dats(attach_dir: pathlib.Path, chat_username: str) -> tuple[dict[str, dict[str, pathlib.Path]], list[tuple[float, str, pathlib.Path]]]:
    """Index all `.dat` files for `chat_username` (md5(chat_username) subdir if present, else full attach)."""
    chat_hash = hashlib.md5(chat_username.encode("utf-8")).hexdigest()
    target_root = attach_dir / chat_hash
    scan_root = target_root if target_root.is_dir() else attach_dir

    by_stem: dict[str, dict[str, pathlib.Path]] = defaultdict(dict)
    by_mtime: list[tuple[float, str, pathlib.Path]] = []
    if not scan_root.is_dir():
        return by_stem, by_mtime

    for p in scan_root.rglob("*.dat"):
        if not p.is_file():
            continue
        name = p.name
        if name.endswith("_h.dat"):
            stem, variant = name[:-6], "h"
        elif name.endswith("_t.dat"):
            stem, variant = name[:-6], "t"
        else:
            stem, variant = name[:-4], "m"
        by_stem[stem][variant] = p
        if variant == "t":
            try:
                by_mtime.append((p.stat().st_mtime, stem, p))
            except OSError:
                pass
    by_mtime.sort(key=lambda x: x[0])
    return by_stem, by_mtime


def _resolve_best_dat(
    stems: list[str],
    create_ts: int,
    by_stem: dict[str, dict[str, pathlib.Path]],
    by_mtime: list[tuple[float, str, pathlib.Path]],
) -> dict[str, pathlib.Path] | None:
    # Merge variants across all matching candidate stems so HD (`h`/`m`) is never shadowed by a thumb-only stem
    merged: dict[str, pathlib.Path] = {}
    for stem in stems:
        if stem in by_stem:
            for k, p in by_stem[stem].items():
                if k not in merged:
                    merged[k] = p
    if merged:
        return merged
    # Timestamp ±15s fallback against `_t.dat` mtime
    if by_mtime and create_ts > 0:
        best_delta = 16.0
        best_stem = None
        for mt, stem, _ in by_mtime:
            d = abs(mt - create_ts)
            if d < best_delta:
                best_delta = d
                best_stem = stem
        if best_stem and best_stem in by_stem:
            return by_stem[best_stem]
    return None


def _export_single_image(
    variants: dict[str, pathlib.Path],
    v2_keys: list[tuple[bytes, int]],
    out_stem_path: pathlib.Path,
    prefer_hd: bool = True,
) -> tuple[pathlib.Path | None, str]:
    """Try HD (`h` -> `m`) decoding (including `wxgf` -> ffmpeg HD JPEG), falling back to `_t` thumb."""
    order = ("h", "m", "t") if prefer_hd else ("t", "m", "h")
    for var in order:
        src = variants.get(var)
        if not src or not src.exists():
            continue
        raw, ext = decode_dat_bytes(src.read_bytes(), v2_keys)
        if raw is None:
            continue
        if ext == ".wxgf":
            dst = out_stem_path.with_suffix(".jpg")
            if decode_wxgf_to_jpg(raw, dst):
                return dst, f"{var}:wxgf_hd"
            # Continue to next variant (e.g. `_t.dat` standard JPEG)
            continue
        if ext != ".bin":
            dst = out_stem_path.with_suffix(ext)
            dst.write_bytes(raw)
            return dst, f"{var}:{ext.lstrip('.')}"
    return None, "failed"


def _load_voice_blobs(media_db_dec: pathlib.Path) -> dict[int, bytes]:
    blobs: dict[int, bytes] = {}
    if not media_db_dec.exists():
        return blobs
    con = sqlite3.connect(media_db_dec)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        for t in tables:
            cols = {r[1].lower(): r[1] for r in con.execute(f"PRAGMA table_info([{t}])").fetchall()}
            svr_col = cols.get("svr_id") or cols.get("server_id") or cols.get("chat_name_id")
            data_col = cols.get("voice_data") or cols.get("data")
            if svr_col and data_col:
                for sid, blob in con.execute(f"SELECT [{svr_col}], [{data_col}] FROM [{t}] WHERE [{data_col}] IS NOT NULL"):
                    if sid and blob:
                        blobs[int(sid)] = bytes(blob)
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return blobs


def build_multimodal_slices_and_timeline(
    output_dir: pathlib.Path,
    media_items: list[dict[str, Any]],
    raw_messages_jsonl: pathlib.Path | None = None,
    title: str = "微信年度全模态记忆时间轴",
) -> dict[str, Any]:
    """Merge exported voice transcripts + image OCR into multimodal monthly slices and offline timeline.html."""
    events: list[dict[str, Any]] = []
    if raw_messages_jsonl and raw_messages_jsonl.exists():
        for line in raw_messages_jsonl.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            if obj.get("is_media_only"):
                continue
            events.append(
                {
                    "kind": "text",
                    "timestamp": obj["timestamp"],
                    "month": obj["month"],
                    "chat": obj.get("chat", ""),
                    "sender": obj.get("account") or obj.get("sender", ""),
                    "text": obj.get("text", ""),
                }
            )

    for m in media_items:
        events.append(m)

    events.sort(key=lambda e: (e.get("timestamp", ""), e.get("kind", "")))

    # 1. Write merged multimodal monthly slices
    mm_dir = output_dir / "slices_multimodal"
    mm_dir.mkdir(parents=True, exist_ok=True)
    by_month: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in events:
        m = ev.get("month") or str(ev.get("timestamp", ""))[:7]
        if m:
            by_month[m].append(ev)

    slice_paths: list[str] = []
    for month in sorted(by_month):
        lines = [f"# {month} 全模态融合切片（文字 + 语音转写 + 图片 OCR）\n\n"]
        for ev in by_month[month]:
            ts = ev.get("timestamp", "")
            sender = ev.get("sender", "")
            chat = ev.get("chat", "")
            kind = ev.get("kind")
            if kind == "text":
                txt = re.sub(r"\s+", " ", ev.get("text", "")).strip()
                if len(txt) >= 12:
                    lines.append(f"[{ts}] [{chat}|{sender}] {txt}\n")
            elif kind == "voice":
                dur = ev.get("duration_sec", 0)
                tr = ev.get("transcript", "").strip()
                if tr:
                    lines.append(f"[{ts}] [{chat}|{sender}] [语音 {dur}s 转写] {tr}\n")
                else:
                    lines.append(f"[{ts}] [{chat}|{sender}] [语音 {dur}s] ({ev.get('rel_path', '')})\n")
            elif kind == "image":
                ocr = ev.get("ocr_text", "").strip()
                if ocr:
                    lines.append(f"[{ts}] [{chat}|{sender}] [图片OCR] {ocr}\n")
                else:
                    lines.append(f"[{ts}] [{chat}|{sender}] [图片] ({ev.get('rel_path', '')})\n")
        sp = mm_dir / f"month_{month}.txt"
        sp.write_text("".join(lines), encoding="utf-8")
        slice_paths.append(str(sp))

    # 2. Build offline warm-editorial timeline.html (100% local, audio player + lightbox gallery)
    months_sorted = sorted(by_month.keys())
    nav_links = "".join(
        f'<a class="m-pill" href="#m-{html_mod.escape(m)}">{html_mod.escape(m)} ({len(by_month[m])})</a>'
        for m in months_sorted
    )
    sections_html: list[str] = []
    for month in months_sorted:
        cards: list[str] = []
        for ev in by_month[month]:
            kind = ev.get("kind", "text")
            ts = html_mod.escape(str(ev.get("timestamp", "")))
            sender = html_mod.escape(str(ev.get("sender", "")))
            chat = html_mod.escape(str(ev.get("chat", "")))
            rel_path = str(ev.get("rel_path", ""))
            body_html = ""
            if kind == "text":
                body_html = f'<div class="txt">{html_mod.escape(ev.get("text", ""))}</div>'
            elif kind == "voice":
                dur = int(ev.get("duration_sec", 0))
                tr = ev.get("transcript", "").strip()
                audio_tag = (
                    f'<audio controls preload="none" src="{html_mod.escape(rel_path)}"></audio>'
                    if rel_path.endswith((".mp3", ".wav", ".m4a"))
                    else f'<div class="meta-note">已导出原始 SILK 音频：{html_mod.escape(rel_path)}</div>'
                )
                tr_html = f'<div class="tr">转写：{html_mod.escape(tr)}</div>' if tr else ""
                body_html = f'<div class="voice-box"><span class="v-badge">语音 {dur}s</span>{audio_tag}{tr_html}</div>'
            elif kind == "image":
                ocr = ev.get("ocr_text", "").strip()
                w = int(ev.get("width", 0) or 0)
                h = int(ev.get("height", 0) or 0)
                is_hd = bool(ev.get("is_hd", True))
                mode_s = str(ev.get("decode_mode", ""))
                dim_txt = f" · {w}×{h}" if (w and h) else ""
                if is_hd:
                    q_badge = f'<span class="q-badge q-hd">高清原图{html_mod.escape(dim_txt)}</span>'
                else:
                    q_badge = f'<span class="q-badge q-thumb">仅本地缩略图{html_mod.escape(dim_txt)}（未缓存高清原图）</span>'
                img_tag = (
                    f'<img loading="lazy" src="{html_mod.escape(rel_path)}" alt="image"/>'
                    if rel_path
                    else ""
                )
                conf = float(ev.get("ocr_confidence", 0.0) or 0.0)
                conf_lbl = f"（置信度 {int(round(conf * 100))}%）" if conf > 0 else ""
                skip_reason = str(ev.get("ocr_skipped_reason", "") or "")
                if ocr:
                    ocr_html = f'<div class="ocr">OCR{conf_lbl}：\n{html_mod.escape(ocr)}</div>'
                elif skip_reason == "low_res_thumb":
                    ocr_html = '<div class="meta-note">已自动跳过低清缩略图 OCR（避免糊图乱码；在电脑微信中点开该原图后重跑即可高清识别）</div>'
                else:
                    ocr_html = ""
                body_html = f'<div class="img-box">{q_badge}{img_tag}{ocr_html}</div>'
            cards.append(
                f'<div class="item" data-kind="{html_mod.escape(kind)}">'
                f'<div class="meta"><span class="ts">{ts}</span><span class="who">{sender}</span>'
                f'<span class="chat">{chat}</span><span class="ktag k-{html_mod.escape(kind)}">{html_mod.escape(kind)}</span></div>'
                f"{body_html}</div>"
            )
        sections_html.append(
            f'<section id="m-{html_mod.escape(month)}" class="month-sec">'
            f'<h2>{html_mod.escape(month)}</h2>{"".join(cards)}</section>'
        )

    img_count = sum(1 for e in events if e.get("kind") == "image")
    voice_count = sum(1 for e in events if e.get("kind") == "voice")
    text_count = sum(1 for e in events if e.get("kind") == "text")

    timeline_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html_mod.escape(title)}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, "PingFang SC", "Hiragino Sans GB", sans-serif; background: #FAF7F2; color: #2C2926; }}
  header {{ position: sticky; top: 0; z-index: 20; background: #FAF7F2; border-bottom: 1.5px solid #E5DDD3; padding: 16px 24px; }}
  h1 {{ margin: 0 0 8px; font-size: 22px; color: #1F1C1A; }}
  .stats {{ font-size: 13px; color: #6B655E; margin-bottom: 10px; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .btn {{ border: 1px solid #D5CCC0; background: #FFF; color: #2C2926; padding: 5px 12px; border-radius: 6px; cursor: pointer; font-size: 13px; }}
  .btn.active {{ background: #A63429; color: #FFF; border-color: #A63429; }}
  .months {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }}
  .m-pill {{ text-decoration: none; font-size: 12px; color: #1E4D3B; background: #EAF2ED; padding: 3px 10px; border-radius: 99px; }}
  main {{ max-width: 920px; margin: 20px auto 60px; padding: 0 20px; }}
  .month-sec h2 {{ font-size: 18px; color: #A63429; border-bottom: 2px solid #2C2926; padding-bottom: 6px; margin-top: 28px; }}
  .item {{ background: #FFF; border: 1px solid #E6DED4; border-radius: 10px; padding: 12px 16px; margin: 10px 0; }}
  .item.hidden {{ display: none; }}
  .meta {{ display: flex; gap: 10px; align-items: center; font-size: 12px; color: #7C746C; margin-bottom: 6px; flex-wrap: wrap; }}
  .ts {{ font-family: ui-monospace, Menlo, monospace; }}
  .who {{ font-weight: 700; color: #1F1C1A; }}
  .ktag {{ padding: 1px 7px; border-radius: 4px; font-size: 11px; font-weight: 600; }}
  .k-text {{ background: #F2EFEA; color: #5C564F; }}
  .k-voice {{ background: #EAF2ED; color: #1E4D3B; }}
  .k-image {{ background: #FBF1EE; color: #A63429; }}
  .txt {{ font-size: 15px; line-height: 1.65; white-space: pre-wrap; }}
  .voice-box {{ display: flex; flex-direction: column; gap: 8px; }}
  .v-badge {{ display: inline-block; width: fit-content; background: #1E4D3B; color: #FFF; font-size: 12px; padding: 2px 8px; border-radius: 4px; }}
  audio {{ max-width: 100%; height: 34px; }}
  .tr, .ocr {{ font-size: 14px; background: #FAF7F2; border-left: 3px solid #A63429; padding: 8px 12px; border-radius: 0 6px 6px 0; color: #2C2926; line-height: 1.55; white-space: pre-wrap; }}
  .q-badge {{ display: inline-block; width: fit-content; font-size: 11px; padding: 2px 8px; border-radius: 4px; margin-bottom: 6px; }}
  .q-hd {{ background: #EAF2ED; color: #1E4D3B; font-weight: 600; }}
  .q-thumb {{ background: #F2EFEA; color: #7C746C; }}
  .meta-note {{ font-size: 12px; color: #7C746C; margin-top: 4px; }}
  .img-box img {{ max-width: 360px; max-height: 460px; border-radius: 8px; border: 1px solid #E4DDD3; display: block; margin-bottom: 8px; cursor: zoom-in; }}
  .search-in {{ border: 1px solid #D5CCC0; background: #FFF; color: #2C2926; padding: 5px 10px; border-radius: 6px; font-size: 13px; min-width: 220px; }}
  .lb {{ display: none; position: fixed; inset: 0; z-index: 99; background: rgba(20, 18, 16, 0.88); align-items: center; justify-content: center; padding: 24px; cursor: zoom-out; }}
  .lb.open {{ display: flex; }}
  .lb img {{ max-width: 94vw; max-height: 92vh; border-radius: 8px; box-shadow: 0 12px 40px rgba(0,0,0,0.45); }}
</style>
</head>
<body>
<header>
  <h1>{html_mod.escape(title)}</h1>
  <div class="stats">100% 本地离线相册与记忆档案 · 文字 {text_count} 条 · 语音 {voice_count} 条 · 图片 {img_count} 张</div>
  <div class="controls">
    <button class="btn active" onclick="filterKind('all', this)">全部</button>
    <button class="btn" onclick="filterKind('image', this)">仅图片 ({img_count})</button>
    <button class="btn" onclick="filterKind('voice', this)">仅语音 ({voice_count})</button>
    <button class="btn" onclick="filterKind('text', this)">仅文字 ({text_count})</button>
    <input id="q" class="search-in" type="search" placeholder="搜索文字 / 语音转写 / 图片 OCR..." oninput="applyFilters()"/>
  </div>
  <div class="months">{nav_links}</div>
</header>
<main>{"".join(sections_html)}</main>
<div id="lb" class="lb" onclick="closeLb()"><img id="lb-img" alt="preview"/></div>
<script>
let currentKind = 'all';
function filterKind(kind, btn) {{
  currentKind = kind;
  document.querySelectorAll('.btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  applyFilters();
}}
function applyFilters() {{
  const q = (document.getElementById('q').value || '').trim().toLowerCase();
  document.querySelectorAll('.item').forEach(el => {{
    const kindOk = currentKind === 'all' || el.dataset.kind === currentKind;
    const textOk = !q || el.textContent.toLowerCase().includes(q);
    el.classList.toggle('hidden', !(kindOk && textOk));
  }});
}}
document.querySelectorAll('.img-box img').forEach(img => {{
  img.addEventListener('click', () => {{
    document.getElementById('lb-img').src = img.src;
    document.getElementById('lb').classList.add('open');
  }});
}});
function closeLb() {{ document.getElementById('lb').classList.remove('open'); }}
document.addEventListener('keydown', e => {{ if (e.key === 'Escape') closeLb(); }});
</script>
</body>
</html>
"""
    timeline_path = output_dir / "timeline.html"
    timeline_path.write_text(timeline_html, encoding="utf-8")
    return {
        "multimodal_slices": slice_paths,
        "timeline_html": str(timeline_path),
        "counts": {"text": text_count, "voice": voice_count, "image": img_count},
    }


def cmd_media_doctor(args: argparse.Namespace) -> int:
    cli_dir = pathlib.Path(args.cli_dir).expanduser()
    cfg, cfg_err = wme.load_wechat_cli_config(cli_dir)
    keys_path = cli_dir / "all_keys.json"
    keys = json.loads(keys_path.read_text(encoding="utf-8")) if keys_path.exists() else {}

    aes_ok = _import_aes() is not None
    zstd_ok = _import_zstd() is not None
    ffmpeg_ok = bool(shutil.which("ffmpeg"))
    coli_ok = bool(shutil.which("coli"))
    whisper_ok = bool(shutil.which("whisper"))
    vision_ocr_ok = platform.system() == "Darwin" and bool(shutil.which("swift"))

    silk_decoder = None
    try:
        import pilk  # type: ignore  # noqa: F401
        silk_decoder = "pilk"
    except ImportError:
        try:
            import pysilk  # type: ignore  # noqa: F401
            silk_decoder = "pysilk"
        except ImportError:
            if shutil.which("silk_v3_decoder") or shutil.which("decoder"):
                silk_decoder = "cli"

    has_msg_key = bool(_extract_key_hex(keys, "message/message_0.db"))
    has_hl_key = bool(_extract_key_hex(keys, "hardlink/hardlink.db"))
    has_media_key = bool(_extract_key_hex(keys, "message/media_0.db"))

    v2_keys_count = 0
    if cfg and cfg.get("db_dir"):
        acc_dir = pathlib.Path(str(cfg["db_dir"])).expanduser().parent
        v2_keys_count = len(derive_v2_image_keys_candidates(acc_dir))

    next_actions: list[str] = []
    if not aes_ok:
        next_actions.append("Install AES library for DB/image decryption: `pip install pycryptodome`")
    if not zstd_ok:
        next_actions.append("Install zstandard for WeChat 4.x XML decompression: `pip install zstandard`")
    if not has_media_key:
        next_actions.append(
            "media_0.db key not in all_keys.json. "
            "On macOS WeChat 4.1.9 - 4.2.x (where `wechat-cli init` returns 0 keys): DO NOT run `init --force`; "
            "run `python3 scripts/wechat_media_export.py scan-keys-macos` (safe incremental 32-byte XOR mask recovery, "
            "backs up existing keys first, credit: zhuobichen/weflow-cli MIT). "
            "On WeChat <= 4.1.8.100: back up all_keys.json first, play 1 voice in WeChat, then run `sudo wechat-cli init --force`. "
            "Or pass `--no-voices` to export HD images & OCR immediately."
        )
    if not silk_decoder:
        next_actions.append("For SILK -> MP3 voice playback: `pip install pilk` (raw .silk export still works without it).")
    if not ffmpeg_ok:
        next_actions.append("Install ffmpeg (`brew install ffmpeg`) for HD wxgf image decoding and MP3 encoding.")

    report = {
        "os": platform.system(),
        "aes_ready": aes_ok,
        "zstd_ready": zstd_ok,
        "ffmpeg_ready": ffmpeg_ok,
        "message_db_key_present": has_msg_key,
        "hardlink_db_key_present": has_hl_key,
        "media_voice_db_key_present": has_media_key,
        "v2_image_key_candidates_found": v2_keys_count,
        "silk_decoder": silk_decoder,
        "offline_asr_engines": [e for e, ok in (("coli", coli_ok), ("whisper", whisper_ok)) if ok],
        "macos_apple_vision_ocr_ready": vision_ocr_ok,
        "image_export_ready": bool(aes_ok and zstd_ok and has_msg_key and v2_keys_count > 0),
        "voice_export_ready": bool(aes_ok and has_msg_key and has_media_key),
        "next_actions": next_actions,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_export_media(args: argparse.Namespace) -> int:
    cli_dir = pathlib.Path(args.cli_dir).expanduser()
    mirror_root = pathlib.Path(args.mirror_root).expanduser()
    out_dir = pathlib.Path(args.output_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Privacy guard .gitignore (idempotent append so reusing `extract` output_dir stays protected)
    gi = out_dir / ".gitignore"
    required_ignores = ["images/", "voices/", "media_manifest.jsonl", "slices_multimodal/", "timeline.html"]
    existing_lines = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    missing_ignores = [line for line in required_ignores if line not in existing_lines]
    if missing_ignores:
        updated = existing_lines + missing_ignores
        gi.write_text("\n".join(updated) + "\n", encoding="utf-8")

    if not args.skip_sync:
        wme.sync_db_mirror(cli_dir, mirror_root, max_age_min=0 if args.force_sync else args.max_age_min, force=args.force_sync)

    cfg, err = wme.load_wechat_cli_config(cli_dir)
    if err or not cfg or not cfg.get("db_dir"):
        raise RuntimeError("Missing valid wechat-cli config.json")
    live_acc_dir = pathlib.Path(str(cfg["db_dir"])).expanduser().parent
    attach_dir = live_acc_dir / "msg" / "attach"
    mirror_db = mirror_root / "db_mirror"
    if not (mirror_db / "message").is_dir():
        raise RuntimeError(
            f"Mirror database directory not found at {mirror_db}. "
            "Remove `--skip-sync` or run `wechat_mirror_extract.py sync --force` first."
        )
    keys = json.loads((cli_dir / "all_keys.json").read_text(encoding="utf-8"))
    zstd_dctx = _import_zstd()

    start_ts = int(dt.datetime.fromisoformat(f"{args.start_date}T00:00:00").timestamp())
    end_ts = int(dt.datetime.fromisoformat(f"{args.end_date}T23:59:59").timestamp())
    chat_specs = wme.parse_chat_specs(args.chat)
    account_specs = wme.parse_account_specs(args.account) if args.account else []
    v2_keys = derive_v2_image_keys_candidates(live_acc_dir)

    img_out_dir = out_dir / "images"
    voice_out_dir = out_dir / "voices"
    img_out_dir.mkdir(parents=True, exist_ok=True)
    voice_out_dir.mkdir(parents=True, exist_ok=True)

    exported_items: list[dict[str, Any]] = []
    stats = Counter()
    warnings: list[str] = []

    with tempfile.TemporaryDirectory() as td:
        tdp = pathlib.Path(td)
        contact_dec = tdp / "contact.db"
        hl_dec = tdp / "hardlink.db"
        media_dec = tdp / "media_0.db"

        if k := _extract_key_hex(keys, "contact/contact.db"):
            decrypt_sqlcipher_db(mirror_db / "contact" / "contact.db", contact_dec, k)
        if k := _extract_key_hex(keys, "hardlink/hardlink.db"):
            decrypt_sqlcipher_db(mirror_db / "hardlink" / "hardlink.db", hl_dec, k)
        if args.voices:
            if k := _extract_key_hex(keys, "message/media_0.db"):
                decrypt_sqlcipher_db(mirror_db / "message" / "media_0.db", media_dec, k)
            else:
                warnings.append(
                    "all_keys.json 缺少 message/media_0.db 密钥。"
                    "若 macOS 微信版本为 4.1.9–4.2.x，请运行安全增量命令 `python3 scripts/wechat_media_export.py scan-keys-macos`（不覆盖旧密钥）；"
                    "若为微信 <= 4.1.8.100，请先备份 all_keys.json、点播 1 条语音后再试 `sudo wechat-cli init --force`；"
                    "也可直接加 `--no-voices` 仅导出高清图片与 OCR。"
                )

        names = _load_contact_names(contact_dec)
        hl_map = _build_hardlink_md5_map(hl_dec)
        voice_blobs = _load_voice_blobs(media_dec) if media_dec.exists() else {}

        # Decrypt all message_*.db files present in mirror
        msg_dbs: list[pathlib.Path] = []
        msg_dir = mirror_db / "message"
        for db_p in sorted(msg_dir.glob("message_*.db")):
            if db_p.name.endswith(("_fts.db", "_resource.db")):
                continue
            rel = f"message/{db_p.name}"
            if k := _extract_key_hex(keys, rel):
                out_db = tdp / db_p.name
                if decrypt_sqlcipher_db(db_p, out_db, k):
                    msg_dbs.append(out_db)

        for chat_label, chat_target in chat_specs:
            # Resolve chat_username if user passed display name instead of wxid/xxx@chatroom
            chat_username = chat_target
            if "@" not in chat_target and not chat_target.startswith("wxid_"):
                for uname, disp in names.items():
                    if disp == chat_target or chat_target in disp:
                        chat_username = uname
                        break
            tbl_name = "Msg_" + hashlib.md5(chat_username.encode("utf-8")).hexdigest()
            is_group = chat_username.endswith("@chatroom")
            by_stem, by_mtime = _index_attach_dats(attach_dir, chat_username) if args.images else ({}, [])

            for mdb in msg_dbs:
                con = sqlite3.connect(mdb)
                try:
                    exists = con.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl_name,)
                    ).fetchone()
                    if not exists:
                        continue
                    id_to_user = dict(con.execute("SELECT rowid, user_name FROM Name2Id").fetchall())
                    want_types = []
                    if args.images:
                        want_types.append(3)
                    if args.voices:
                        want_types.append(34)
                    if not want_types:
                        continue
                    placeholders = ",".join("?" for _ in want_types)
                    order_sql = "DESC" if args.newest_first else "ASC"
                    rows = con.execute(
                        f"SELECT local_id, server_id, local_type, create_time, real_sender_id, "
                        f"message_content, packed_info_data, WCDB_CT_message_content "
                        f"FROM [{tbl_name}] "
                        f"WHERE (local_type & 4294967295) IN ({placeholders}) "
                        f"AND create_time >= ? AND create_time <= ? "
                        f"ORDER BY create_time {order_sql}",
                        (*want_types, start_ts, end_ts),
                    ).fetchall()

                    for local_id, server_id, local_type, cts, rsid, mc, pid, ct_flag in rows:
                        imgs_done = (not args.images) or (args.max_images > 0 and stats["images_exported"] >= args.max_images)
                        voices_done = (not args.voices) or (args.max_voices > 0 and stats["voices_exported"] >= args.max_voices)
                        if imgs_done and voices_done:
                            break
                        base_type = local_type & 0xFFFFFFFF
                        sender_uname = id_to_user.get(rsid, "")
                        sender_disp = names.get(sender_uname, sender_uname or "我")
                        if not is_group and sender_uname != chat_username:
                            sender_disp = "我"
                        acc_label = wme.match_account(sender_disp, account_specs)
                        if acc_label is None:
                            continue

                        ts_dt = dt.datetime.fromtimestamp(cts)
                        ts_str = ts_dt.strftime("%Y-%m-%d %H:%M:%S")
                        month = ts_dt.strftime("%Y-%m")
                        stamp = ts_dt.strftime("%Y%m%d_%H%M%S")
                        safe_who = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", acc_label)[:16] or "user"
                        xml_str = _decompress_content(mc, ct_flag, zstd_dctx)

                        if base_type == 3 and args.images:
                            if args.max_images > 0 and stats["images_exported"] >= args.max_images:
                                continue
                            md5_cands = [m.lower() for m in re.findall(r'md5="([0-9a-fA-F]{32})"', xml_str)]
                            if pid:
                                md5_cands += [m.decode().lower() for m in re.findall(rb"[0-9a-f]{32}", bytes(pid))]
                            stems: list[str] = []
                            for m_hex in dict.fromkeys(md5_cands):
                                stems.extend(hl_map.get(m_hex, []))
                                stems.append(m_hex)
                            variants = _resolve_best_dat(stems, cts, by_stem, by_mtime)
                            if not variants:
                                stats["images_missing_on_disk"] += 1
                                continue
                            if args.hd_only and not ("h" in variants or "m" in variants):
                                stats["images_skipped_thumb_only"] += 1
                                continue
                            tag_id = (md5_cands[0][:8] if md5_cands else str(local_id))
                            dst_stem = img_out_dir / f"{stamp}_{safe_who}_{tag_id}"
                            saved_path, mode = _export_single_image(variants, v2_keys, dst_stem, prefer_hd=True)
                            if saved_path:
                                w_px, h_px = _read_image_size(saved_path)
                                is_hd = not mode.startswith("t:") and (min(w_px, h_px) >= args.ocr_min_px or max(w_px, h_px) >= 600)
                                stats["images_exported"] += 1
                                stats[f"img_mode_{mode}"] += 1
                                exported_items.append(
                                    {
                                        "kind": "image",
                                        "chat": chat_label,
                                        "timestamp": ts_str,
                                        "month": month,
                                        "sender": acc_label,
                                        "decode_mode": mode,
                                        "width": w_px,
                                        "height": h_px,
                                        "is_hd": is_hd,
                                        "rel_path": saved_path.relative_to(out_dir).as_posix(),
                                        "abs_path": str(saved_path),
                                        "ocr_text": "",
                                        "ocr_confidence": 0.0,
                                        "ocr_skipped_reason": "",
                                    }
                                )
                            else:
                                stats["images_decode_failed"] += 1

                        elif base_type == 34 and args.voices:
                            if args.max_voices > 0 and stats["voices_exported"] >= args.max_voices:
                                continue
                            dur_ms = 0
                            m_dur = re.search(r'voicelength="(\d+)"', xml_str)
                            if m_dur:
                                dur_ms = int(m_dur.group(1))
                            dur_sec = max(1, round(dur_ms / 1000.0)) if dur_ms else 0
                            blob = voice_blobs.get(int(server_id or 0))
                            if not blob:
                                stats["voices_missing_blob"] += 1
                                continue
                            silk_path = voice_out_dir / f"{stamp}_{safe_who}_{dur_sec}s_{server_id}.silk"
                            silk_path.write_bytes(normalize_silk_bytes(blob))
                            final_path = silk_path
                            mp3_path = silk_path.with_suffix(".mp3")
                            ok_mp3, mp3_reason = decode_silk_to_mp3(silk_path, mp3_path)
                            transcript = ""
                            if ok_mp3:
                                final_path = mp3_path
                                silk_path.unlink(missing_ok=True)
                                stats["voices_mp3"] += 1
                                tr, _eng = transcribe_audio_offline(mp3_path, engine=args.transcribe)
                                if tr:
                                    transcript = tr
                                    stats["voices_transcribed"] += 1
                            else:
                                stats[f"voices_silk_only_{mp3_reason}"] += 1
                            stats["voices_exported"] += 1
                            stats["voices_total_sec"] += dur_sec
                            exported_items.append(
                                {
                                    "kind": "voice",
                                    "chat": chat_label,
                                    "timestamp": ts_str,
                                    "month": month,
                                    "sender": acc_label,
                                    "duration_sec": dur_sec,
                                    "rel_path": final_path.relative_to(out_dir).as_posix(),
                                    "abs_path": str(final_path),
                                    "transcript": transcript,
                                }
                            )
                finally:
                    con.close()

    # Always sort exported items chronologically (important when --newest-first was used)
    exported_items.sort(key=lambda x: str(x.get("timestamp", "")))

    # Optional macOS Apple Vision batch OCR on exported images (strict HD resolution gate by default!)
    if args.ocr in ("auto", "vision") and exported_items:
        ocr_targets: list[pathlib.Path] = []
        for it in exported_items:
            if it["kind"] != "image":
                continue
            if not args.ocr_include_thumbs and not it.get("is_hd", False):
                it["ocr_skipped_reason"] = "low_res_thumb"
                stats["images_ocr_skipped_lowres"] += 1
                continue
            ocr_targets.append(pathlib.Path(it["abs_path"]))
        if ocr_targets:
            ocr_map = run_batch_vision_ocr(ocr_targets, min_confidence=args.ocr_min_conf)
            for it in exported_items:
                if it["kind"] == "image" and it["abs_path"] in ocr_map:
                    rec = ocr_map[it["abs_path"]]
                    it["ocr_text"] = str(rec.get("text") or "")
                    it["ocr_confidence"] = float(rec.get("confidence") or 0.0)
                    if it["ocr_text"]:
                        stats["images_ocr_hits"] += 1

    # Write clean manifest (omit local absolute paths for privacy hygiene)
    manifest_path = out_dir / "media_manifest.jsonl"
    with manifest_path.open("w", encoding="utf-8") as fh:
        for it in exported_items:
            clean = {k: v for k, v in it.items() if k != "abs_path"}
            fh.write(json.dumps(clean, ensure_ascii=False) + "\n")

    raw_jsonl = pathlib.Path(args.merge_raw_jsonl).expanduser() if args.merge_raw_jsonl else (out_dir / "raw_messages.jsonl")
    mm_info = build_multimodal_slices_and_timeline(
        output_dir=out_dir,
        media_items=[{k: v for k, v in it.items() if k != "abs_path"} for it in exported_items],
        raw_messages_jsonl=raw_jsonl if raw_jsonl.exists() else None,
        title=args.timeline_title,
    )

    result = {
        "ok": True,
        "output_dir": str(out_dir),
        "media_manifest": str(manifest_path),
        "stats": dict(stats),
        "warnings": warnings,
        **mm_info,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


MACOS_XOR32_SCANNER_C = r"""
/* macOS WeChat 4.1.9 - 4.2.x SQLCipher key recovery via 32-byte periodic XOR mask inversion.
 * Algorithm credit: zhuobichen/weflow-cli (MIT License).
 * Verified against macOS Apple Silicon WeChat 4.2.x; validates every recovered key against SQLCipher 4
 * page-1 AES-256-CBC header via Apple CommonCrypto, and writes JSON ONLY to a 0600 file (never stdout).
 */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <mach/vm_region.h>
#include <CommonCrypto/CommonCryptor.h>
#include <CommonCrypto/CommonKeyDerivation.h>

static int hexval(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int hex2bytes(const char *hex, uint8_t *out, size_t n) {
    for (size_t i = 0; i < n; i++) {
        int hi = hexval(hex[2*i]), lo = hexval(hex[2*i+1]);
        if (hi < 0 || lo < 0) return 0;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return 1;
}

static int verify_page1_aes(const uint8_t key32[32], const uint8_t page1[4096]) {
    const uint8_t *iv = page1 + 4096 - 80;
    uint8_t out[16];
    size_t moved = 0;
    CCCryptorStatus st = CCCrypt(
        kCCDecrypt, kCCAlgorithmAES, kCCOptionECBMode,
        key32, 32, NULL,
        page1 + 16, 16, out, sizeof(out), &moved
    );
    if (st != kCCSuccess || moved != 16) return 0;
    uint8_t d[8];
    for (int i = 0; i < 8; i++) d[i] = out[i] ^ iv[i];
    return (d[0] == 0x10 && d[1] == 0x00 &&
            (d[2] == 1 || d[2] == 2) && (d[3] == 1 || d[3] == 2) &&
            d[4] == 0x50 && d[5] == 64 && d[6] == 32 && d[7] == 32);
}

typedef struct {
    char rel_name[256];
    uint8_t page1[4096];
    char salt_hex[33];
    int found;
    uint8_t enc_key[32];
} TargetDB;

static void check_window(const uint8_t *W, TargetDB *t) {
    if (t->found) return;
    unsigned char m0 = (unsigned char)(W[0] ^ 'x');
    unsigned char m1 = (unsigned char)(W[1] ^ '\'');
    unsigned char m2 = (unsigned char)(W[66] ^ t->salt_hex[0]);
    if ((unsigned char)(W[98] ^ m2) != '\'') return;
    if ((unsigned char)(W[96] ^ t->salt_hex[30]) != m0) return;
    if ((unsigned char)(W[97] ^ t->salt_hex[31]) != m1) return;

    unsigned char mask[32];
    for (int k = 0; k < 32; k++) mask[(66 + k) % 32] = (unsigned char)(W[66 + k] ^ t->salt_hex[k]);

    char plain[99];
    for (int j = 0; j < 99; j++) plain[j] = (char)(W[j] ^ mask[j % 32]);
    if (plain[0] != 'x' || plain[1] != '\'' || plain[98] != '\'') return;
    for (int j = 2; j < 98; j++) if (hexval(plain[j]) < 0) return;
    for (int k = 0; k < 32; k++) {
        char c = plain[66 + k];
        if (c >= 'A' && c <= 'F') c = (char)(c - 'A' + 'a');
        if (c != t->salt_hex[k]) return;
    }

    uint8_t cand[32];
    if (!hex2bytes(plain + 2, cand, 32)) return;
    if (verify_page1_aes(cand, t->page1)) {
        memcpy(t->enc_key, cand, 32);
        t->found = 1;
        printf("VERIFIED db=%s\n", t->rel_name);
        fflush(stdout);
        return;
    }
    uint8_t dk[32];
    if (CCKeyDerivationPBKDF(kCCPBKDF2, (const char*)cand, 32, t->page1, 16, kCCPRFHmacAlgSHA512, 256000, dk, 32) == kCCSuccess) {
        if (verify_page1_aes(dk, t->page1)) {
            memcpy(t->enc_key, dk, 32);
            t->found = 1;
            printf("VERIFIED_PBKDF2 db=%s\n", t->rel_name);
            fflush(stdout);
        }
    }
}

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "Usage: %s <pid> <targets_tsv> <out_tsv>\n", argv[0]);
        return 2;
    }
    pid_t pid = (pid_t)atoi(argv[1]);
    FILE *tf = fopen(argv[2], "r");
    if (!tf) { perror("targets"); return 3; }

    TargetDB *dbs = (TargetDB *)calloc(64, sizeof(TargetDB));
    int ndb = 0;
    char line[1024];
    static const char *hd = "0123456789abcdef";
    while (fgets(line, sizeof(line), tf) && ndb < 64) {
        char *tab = strchr(line, '\t');
        if (!tab) continue;
        *tab = 0;
        char *p1_path = tab + 1;
        size_t l = strlen(p1_path);
        while (l && (p1_path[l-1] == '\n' || p1_path[l-1] == '\r')) p1_path[--l] = 0;
        FILE *pf = fopen(p1_path, "rb");
        if (!pf) continue;
        if (fread(dbs[ndb].page1, 1, 4096, pf) == 4096) {
            strncpy(dbs[ndb].rel_name, line, sizeof(dbs[ndb].rel_name) - 1);
            for (int i = 0; i < 16; i++) {
                dbs[ndb].salt_hex[2*i]   = hd[dbs[ndb].page1[i] >> 4];
                dbs[ndb].salt_hex[2*i+1] = hd[dbs[ndb].page1[i] & 15];
            }
            dbs[ndb].salt_hex[32] = 0;
            ndb++;
        }
        fclose(pf);
    }
    fclose(tf);
    if (ndb == 0) { free(dbs); return 4; }

    task_t task = MACH_PORT_NULL;
    kern_return_t kr = task_for_pid(mach_task_self(), pid, &task);
    if (kr != KERN_SUCCESS) {
        fprintf(stderr, "task_for_pid failed kr=%d (run with sudo and ensure WeChat has get-task-allow or SIP disabled)\n", (int)kr);
        free(dbs);
        return 5;
    }

    mach_vm_address_t addr = 0;
    mach_vm_size_t size = 0;
    natural_t depth = 0;
    vm_region_submap_info_data_64_t info;
    mach_msg_type_number_t count = VM_REGION_SUBMAP_INFO_COUNT_64;
    const size_t chunk = 4u << 20;
    uint8_t *buf = (uint8_t *)malloc(chunk + 128);
    int found_cnt = 0;
    unsigned long long scanned_bytes = 0;

    while (found_cnt < ndb) {
        kr = mach_vm_region_recurse(task, &addr, &size, &depth, (vm_region_recurse_info_t)&info, &count);
        if (kr != KERN_SUCCESS) break;
        count = VM_REGION_SUBMAP_INFO_COUNT_64;
        if (info.is_submap) { depth++; continue; }
        if ((info.protection & VM_PROT_READ) && (info.protection & VM_PROT_WRITE) && size > 0) {
            for (mach_vm_address_t off = 0; off < size && found_cnt < ndb; off += chunk) {
                size_t want = (size - off > chunk + 128) ? chunk + 128 : (size_t)(size - off);
                mach_vm_size_t got = 0;
                kr = mach_vm_read_overwrite(task, addr + off, want, (mach_vm_address_t)buf, &got);
                if (kr == KERN_SUCCESS && got >= 99) {
                    scanned_bytes += got;
                    size_t limit = (size_t)got - 99;
                    for (size_t i = 0; i <= limit; i++) {
                        for (int d = 0; d < ndb; d++) {
                            if (!dbs[d].found) {
                                check_window(buf + i, &dbs[d]);
                                if (dbs[d].found) found_cnt++;
                            }
                        }
                    }
                }
            }
        }
        addr += size;
    }
    free(buf);
    mach_port_deallocate(mach_task_self(), task);

    FILE *out = fopen(argv[3], "wb");
    if (!out) { free(dbs); return 7; }
    for (int d = 0; d < ndb; d++) {
        if (dbs[d].found) {
            fprintf(out, "%s\t", dbs[d].rel_name);
            for (int i = 0; i < 32; i++) fprintf(out, "%02x", dbs[d].enc_key[i]);
            fprintf(out, "\n");
        }
    }
    fclose(out);
    printf("SCAN_SUMMARY targets=%d found=%d scanned_mb=%.1f\n", ndb, found_cnt, (double)scanned_bytes / (1024.0 * 1024.0));
    free(dbs);
    return found_cnt > 0 ? 0 : 1;
}
"""


def recover_xor32_key_blob(window_99b: bytes, salt_hex_32: str) -> str | None:
    """Pure-Python reference of the 32-byte periodic XOR mask inversion for WeChat 4.1.9 - 4.2.x.

    Given a 99-byte memory window holding `x'<64hex key><32hex salt>' XOR mask[i % 32]` and the known
    32-char lowercase hex salt (page-1 bytes 0..15 of the target DB), returns the 64-char hex key or None.
    Credit: zhuobichen/weflow-cli (MIT License).
    """
    if len(window_99b) < 99 or len(salt_hex_32) != 32:
        return None
    salt_b = salt_hex_32.lower().encode("ascii")
    m0 = window_99b[0] ^ ord("x")
    m1 = window_99b[1] ^ ord("'")
    m2 = window_99b[66] ^ salt_b[0]
    if (window_99b[98] ^ m2) != ord("'"):
        return None
    if (window_99b[96] ^ salt_b[30]) != m0:
        return None
    if (window_99b[97] ^ salt_b[31]) != m1:
        return None
    mask = [0] * 32
    for k in range(32):
        mask[(66 + k) % 32] = window_99b[66 + k] ^ salt_b[k]
    plain = bytes(window_99b[j] ^ mask[j % 32] for j in range(99))
    if not (plain.startswith(b"x'") and plain.endswith(b"'")):
        return None
    body = plain[2:98].decode("ascii", errors="ignore").lower()
    if len(body) != 96 or any(ch not in "0123456789abcdef" for ch in body):
        return None
    if body[64:96] != salt_hex_32.lower():
        return None
    return body[:64]


def cmd_scan_keys_macos(args: argparse.Namespace) -> int:
    """Safely capture missing SQLCipher keys (e.g. message/media_0.db) on macOS WeChat 4.1.9 - 4.2.x.

    Uses 32-byte periodic XOR mask inversion (credit: zhuobichen/weflow-cli, MIT License).
    Always backs up `~/.wechat-cli/all_keys.json` first and performs incremental merge ONLY (never overwrites).
    """
    if platform.system() != "Darwin":
        raise RuntimeError("`scan-keys-macos` is only supported on macOS (Darwin).")
    cc = shutil.which("clang") or shutil.which("cc")
    if not cc:
        raise RuntimeError("Missing clang compiler. Run `xcode-select --install` first.")

    cli_dir = pathlib.Path(args.cli_dir).expanduser()
    cfg, err = wme.load_wechat_cli_config(cli_dir)
    if err or not cfg or not cfg.get("db_dir"):
        raise RuntimeError("Missing valid ~/.wechat-cli/config.json. Set db_dir or run `wechat-cli init` first.")
    db_dir = pathlib.Path(str(cfg["db_dir"])).expanduser()
    keys_path = cli_dir / "all_keys.json"
    existing_keys: dict[str, Any] = json.loads(keys_path.read_text(encoding="utf-8")) if keys_path.exists() else {}

    # Find running WeChat PID
    pid_res = subprocess.run(["pgrep", "-x", "WeChat"], capture_output=True, text=True)
    pids = [tok for tok in pid_res.stdout.split() if tok.isdigit()]
    if not pids:
        raise RuntimeError("No running WeChat process found. Open and log in to Desktop WeChat first.")
    pid = pids[0]

    # Collect target DBs (all missing encrypted .db files, or user-specified --db)
    wanted = [d.strip().replace("\\", "/") for d in (args.db or []) if d.strip()]
    targets: list[tuple[str, pathlib.Path]] = []
    for db_p in sorted(db_dir.rglob("*.db")):
        if not db_p.is_file() or db_p.stat().st_size < PAGE_SZ:
            continue
        rel = db_p.relative_to(db_dir).as_posix()
        if wanted:
            if rel not in wanted:
                continue
        elif not args.rescan_all and _extract_key_hex(existing_keys, rel):
            continue
        # Skip plaintext SQLite
        if db_p.read_bytes()[:16] == SQLITE_HDR:
            continue
        targets.append((rel, db_p))

    if not targets:
        print(json.dumps({"ok": True, "message": "All target DB keys are already present.", "total_keys": len(existing_keys)}, ensure_ascii=False, indent=2))
        return 0

    with tempfile.TemporaryDirectory(prefix="wtr_xor32_") as td:
        tdp = pathlib.Path(td)
        os.chmod(tdp, 0o700)
        c_src = tdp / "xor32_scan.c"
        bin_p = tdp / "xor32_scan"
        c_src.write_text(MACOS_XOR32_SCANNER_C, encoding="utf-8")
        subprocess.run([cc, "-O3", "-o", str(bin_p), str(c_src)], check=True, capture_output=True, text=True)

        tsv_lines: list[str] = []
        for idx, (rel, db_p) in enumerate(targets):
            p1 = tdp / f"db_{idx}.p1"
            p1.write_bytes(db_p.read_bytes()[:PAGE_SZ])
            tsv_lines.append(f"{rel}\t{p1}")
        targets_tsv = tdp / "targets.tsv"
        out_tsv = tdp / "found.tsv"
        targets_tsv.write_text("\n".join(tsv_lines) + "\n", encoding="utf-8")

        scan_cmd = [str(bin_p), pid, str(targets_tsv), str(out_tsv)]
        if os.geteuid() != 0:
            if args.gui_auth:
                user_name = os.environ.get("USER", "")
                run_sh = tdp / "run_root.sh"
                run_sh.write_text(
                    f"#!/bin/bash\n'{bin_p}' '{pid}' '{targets_tsv}' '{out_tsv}' > '{tdp}/scan.log' 2>&1\n"
                    f"chown -R '{user_name}' '{tdp}'\nchmod 600 '{out_tsv}' 2>/dev/null || true\n",
                    encoding="utf-8",
                )
                os.chmod(run_sh, 0o700)
                subprocess.run(["osascript", "-e", f'do shell script "\'{run_sh}\'" with administrator privileges'], check=False)
                scan_out = (tdp / "scan.log").read_text(encoding="utf-8", errors="ignore") if (tdp / "scan.log").exists() else ""
            else:
                res = subprocess.run(["sudo"] + scan_cmd, capture_output=True, text=True)
                scan_out = (res.stdout or "") + "\n" + (res.stderr or "")
        else:
            res = subprocess.run(scan_cmd, capture_output=True, text=True)
            scan_out = (res.stdout or "") + "\n" + (res.stderr or "")

        recovered: dict[str, str] = {}
        if out_tsv.exists():
            for line in out_tsv.read_text(encoding="utf-8").splitlines():
                if "\t" in line:
                    rel, key_hex = line.split("\t", 1)
                    if len(key_hex.strip()) == 64:
                        recovered[rel.strip()] = key_hex.strip()

        added: list[str] = []
        backup_path = None
        if recovered:
            cli_dir.mkdir(parents=True, exist_ok=True)
            if keys_path.exists():
                stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                backup_path = cli_dir / f"all_keys.json.bak-{stamp}"
                shutil.copy2(keys_path, backup_path)
                os.chmod(backup_path, 0o600)
            for rel, khex in recovered.items():
                if rel not in existing_keys or args.rescan_all:
                    existing_keys[rel] = {"enc_key": khex}
                    added.append(rel)
            tmp_out = keys_path.with_suffix(".json.tmp")
            tmp_out.write_text(json.dumps(existing_keys, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp_out, 0o600)
            os.replace(tmp_out, keys_path)
            os.chmod(keys_path, 0o600)

        print(
            json.dumps(
                {
                    "ok": bool(recovered),
                    "wechat_pid": int(pid),
                    "targets_scanned": len(targets),
                    "recovered_dbs": sorted(recovered.keys()),
                    "added_to_all_keys": sorted(added),
                    "total_keys_now": len(existing_keys),
                    "backup_file": str(backup_path) if backup_path else None,
                    "scanner_log": [ln for ln in scan_out.splitlines() if ln.strip()][-10:],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if recovered else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wechat_media_export.py",
        description="Export WeChat 4.x images (XOR/V1/V2/HD wxgf) & voice messages (SILK->MP3+ASR), run Apple Vision OCR, and build offline timeline.html.",
    )
    p.add_argument("--cli-dir", default=str(wme.DEFAULT_WECHAT_CLI_DIR))
    p.add_argument("--mirror-root", default=str(wme.DEFAULT_MIRROR_ROOT))
    sub = p.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("media-doctor", help="Check image/voice decryption, SILK, ffmpeg, ASR & Apple Vision OCR readiness.")
    p_doc.set_defaults(func=cmd_media_doctor)

    p_scan = sub.add_parser(
        "scan-keys-macos",
        help="Safely recover missing SQLCipher keys (incl. message/media_0.db) on macOS WeChat 4.1.9 - 4.2.x via 32-byte XOR mask inversion (never overwrites existing keys).",
    )
    p_scan.add_argument("--db", action="append", default=[], help="Optional relative DB path(s), e.g. `message/media_0.db` (defaults to all missing encrypted DBs).")
    p_scan.add_argument("--rescan-all", action="store_true", help="Also re-verify DBs already present in all_keys.json.")
    p_scan.add_argument("--gui-auth", action="store_true", help="Use macOS native Touch ID / admin dialog instead of terminal sudo.")
    p_scan.set_defaults(func=cmd_scan_keys_macos)

    p_exp = sub.add_parser("export-media", help="Export images & voices for target chats, run ASR/OCR, and build offline timeline.html.")
    p_exp.add_argument("--chat", action="append", required=True, help="Target chat `label=chat_id_or_name` or `chat_id_or_name` (repeatable).")
    p_exp.add_argument("--account", action="append", default=[], help="Optional sender filter `label=nick1,nick2` (omit for all participants).")
    p_exp.add_argument("--start-date", required=True, help="Start date YYYY-MM-DD.")
    p_exp.add_argument("--end-date", default=dt.date.today().isoformat(), help="End date YYYY-MM-DD.")
    p_exp.add_argument("--output-dir", required=True, help="Output directory (can reuse `extract` output dir to merge text + media).")
    p_exp.add_argument("--merge-raw-jsonl", help="Optional path to `raw_messages.jsonl` for merged multimodal slices & timeline.html.")
    p_exp.add_argument("--images", action=argparse.BooleanOptionalAction, default=True, help="Export & decrypt images (default: true).")
    p_exp.add_argument("--voices", action=argparse.BooleanOptionalAction, default=True, help="Export voices from media_0.db (default: true).")
    p_exp.add_argument("--transcribe", choices=("auto", "coli", "whisper", "none"), default="auto", help="Offline voice-to-text engine.")
    p_exp.add_argument("--ocr", choices=("auto", "vision", "none"), default="auto", help="Local image OCR engine (macOS Apple Vision).")
    p_exp.add_argument("--hd-only", action="store_true", help="Export only locally cached HD/mid images, skipping 180px thumbnails.")
    p_exp.add_argument("--newest-first", action="store_true", help="When capping with --max-images/--max-voices, prioritize most recent messages.")
    p_exp.add_argument("--ocr-include-thumbs", action="store_true", help="Also run OCR on low-res thumbnails (not recommended; prone to garbled text).")
    p_exp.add_argument("--ocr-min-px", type=int, default=360, help="Minimum short-edge pixels required for OCR (default: 360).")
    p_exp.add_argument("--ocr-min-conf", type=float, default=0.55, help="Minimum Apple Vision line confidence threshold (default: 0.55).")
    p_exp.add_argument("--max-images", type=int, default=500, help="Safety cap on exported images per run (0=unlimited).")
    p_exp.add_argument("--max-voices", type=int, default=500, help="Safety cap on exported voices per run (0=unlimited).")
    p_exp.add_argument("--timeline-title", default="微信年度全模态记忆时间轴")
    p_exp.add_argument("--max-age-min", type=float, default=30.0)
    p_exp.add_argument("--force-sync", action="store_true")
    p_exp.add_argument("--skip-sync", action="store_true")
    p_exp.set_defaults(func=cmd_export_media)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
