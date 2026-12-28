#!/usr/bin/env python3
"""WeChat Thought Review — Safe Mirror Sync, Discovery, Extraction & Slicing CLI.

Zero-dependency Python 3.10+ helper designed for AI coding agents and individual users
to safely mirror local WeChat databases (via `@canghe_ai/wechat-cli`), inspect chats/members,
extract multi-account/multi-group chat history, compute quantitative monthly metrics,
and generate token-efficient high-signal monthly slices for thought-evolution review.

Security & privacy invariants:
- NEVER modifies the live WeChat `db_storage` directory (read-only mirror source).
- NEVER prints, logs, or embeds decryption key contents (`all_keys.json`).
- Mirror config/keys stay inside a user-private directory (`0700` dir, `0600` keys).
"""

from __future__ import annotations

import argparse
import calendar
import csv
import datetime as dt
import json
import os
import pathlib
import platform
import re
import shutil
import stat
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

DEFAULT_MIRROR_ROOT = pathlib.Path.home() / ".wechat-thought-review" / "mirror"
DEFAULT_WECHAT_CLI_DIR = pathlib.Path.home() / ".wechat-cli"

# Matches `[2026-07-15 23:41] Sender: content` or `[2026-07-15 23:41:09] Sender: content`
LINE_HEADER_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?)\]\s+([^:\n]+?):\s?(.*)$"
)

# Alternate plain-text export format: `2026-07-15 23:41:09 Sender` followed by body lines
ALT_HEADER_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?)\s+(.+?)\s*$"
)

# Leading media/system placeholder tokens produced by wechat-cli or common exporters
MEDIA_ONLY_RE = re.compile(
    r"^(?:\[(?:图片|表情|动画表情|语音|视频|链接/文件|链接|文件|位置|通话|系统|撤回消息|拍一拍|引用消息)\](?:\s*\([^)]*\))?|\s)+$"
)
LEADING_TAG_RE = re.compile(
    r"^(?:\[(?:图片|表情|动画表情|语音|视频|链接/文件|链接|文件|位置|通话|系统)\](?:\s*\([^)]*\))?\s*)+"
)
EMOJI_BRACKET_RE = re.compile(r"\[[^\]]{1,12}\]")
URL_RE = re.compile(r"https?://\S+")

# Default opinion / reflection signal words for retaining medium-short messages (12-27 chars)
DEFAULT_SIGNAL_WORDS = (
    "觉得",
    "感觉",
    "发现",
    "其实",
    "但是",
    "不过",
    "焦虑",
    "累",
    "崩",
    "难",
    "意义",
    "价值",
    "本质",
    "方向",
    "转型",
    "决定",
    "放弃",
    "坚持",
    "反思",
    "后悔",
    "开心",
    "爽",
    "怕",
    "担心",
    "问题",
    "规律",
    "核心",
    "关键",
    "真香",
    "踩坑",
    "为什么",
    "怎么",
    "不是",
    "而是",
    "应该",
    "需要",
    "越来越",
    "终于",
    "突然",
    "原来",
    "还是",
)

DEFAULT_THEMES: dict[str, list[str]] = {
    "work_career": ["工作", "项目", "业务", "客户", "团队", "老板", "需求", "上线", "复盘", "职业", "变现", "赚钱"],
    "tools_tech": ["工具", "代码", "脚本", "系统", "模型", "AI", "自动化", "效率", "框架", "接口", "开源", "部署"],
    "creation_output": ["写作", "文章", "内容", "视频", "分享", "记录", "选题", "表达", "输出", "粉丝", "阅读"],
    "people_community": ["朋友", "家人", "群", "社群", "交流", "合作", "关系", "沟通", "同事", "伙伴"],
    "health_rhythm": ["睡", "熬夜", "累", "运动", "跑步", "健身", "身体", "生病", "休息", "作息", "饮食"],
    "reflection_values": ["反思", "焦虑", "迷茫", "意义", "价值", "成长", "改变", "坚持", "放弃", "方向", "清醒", "本质"],
}


@dataclass(frozen=True)
class MessageRecord:
    chat: str
    timestamp: str  # Normalized `YYYY-MM-DD HH:MM` or `YYYY-MM-DD HH:MM:SS`
    month: str  # `YYYY-MM`
    hour: int
    sender: str
    account: str
    text: str
    pure_text: str
    is_media_only: bool


def normalize_timestamp(ts: str) -> tuple[str, str, int]:
    """Validate and normalize timestamp string into (normalized_ts, YYYY-MM, hour)."""
    cleaned = re.sub(r"\s+", " ", ts.strip())
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = dt.datetime.strptime(cleaned, fmt)
            norm = parsed.strftime("%Y-%m-%d %H:%M:%S" if fmt.endswith("%S") else "%Y-%m-%d %H:%M")
            return norm, parsed.strftime("%Y-%m"), parsed.hour
        except ValueError:
            continue
    raise ValueError(f"Unsupported timestamp format: {ts!r}")


def clean_pure_text(text: str) -> tuple[str, bool]:
    """Strip media placeholders, bracketed emojis, URLs, and whitespace to measure real text."""
    stripped = text.strip()
    if not stripped:
        return "", True
    if MEDIA_ONLY_RE.match(stripped):
        return "", True
    # Strip quoted reply prefixes like `「张三：...」\n- - - - - - - - - - - - - - -\n`
    if "\n- - - -" in stripped:
        parts = re.split(r"\n(?:- ){5,}-*\n?", stripped, maxsplit=1)
        if len(parts) == 2 and parts[1].strip():
            stripped = parts[1].strip()
    body = LEADING_TAG_RE.sub("", stripped)
    body = URL_RE.sub("", body)
    body = EMOJI_BRACKET_RE.sub("", body)
    body = re.sub(r"\s+", " ", body).strip()
    return body, (len(body) == 0)


def is_pseudo_sender(sender: str) -> bool:
    """Exclude system/pat/nudge pseudo-senders like `[系统]` or `[链接/文件] \"A\" 拍了拍...`."""
    s = sender.strip()
    if not s:
        return True
    if s.startswith("[") or s.startswith("【"):
        return True
    if "拍了拍" in s or "撤回了一条消息" in s or "邀请" in s and "加入了群聊" in s:
        return True
    return False


def parse_wechat_cli_message_item(item: Any) -> tuple[str, str, str] | None:
    """Parse one item from `wechat-cli history --format json` (`str` or future `dict`)."""
    if isinstance(item, str):
        lines = item.splitlines()
        if not lines:
            return None
        match = LINE_HEADER_RE.match(lines[0].strip())
        if not match:
            return None
        ts, sender, first_body = match.group(1), match.group(2).strip(), match.group(3)
        if is_pseudo_sender(sender):
            return None
        rest = "\n".join(lines[1:])
        full_text = f"{first_body}\n{rest}".strip() if rest else first_body.strip()
        return ts, sender, full_text

    if isinstance(item, dict):
        raw_ts = item.get("time") or item.get("timestamp") or item.get("created_at") or ""
        if isinstance(raw_ts, (int, float)):
            # Handle epoch seconds or milliseconds
            sec = raw_ts / 1000.0 if raw_ts > 1e11 else float(raw_ts)
            raw_ts = dt.datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M:%S")
        sender = str(
            item.get("sender_name")
            or item.get("sender")
            or item.get("display_name")
            or item.get("nick_name")
            or ""
        ).strip()
        if not raw_ts or is_pseudo_sender(sender):
            return None
        content = str(item.get("content") or item.get("text") or item.get("message") or "").strip()
        return str(raw_ts), sender, content

    return None


def parse_plain_text_stream(raw_text: str) -> list[tuple[str, str, str]]:
    """Parse plain-text chat export supporting `[YYYY-MM-DD HH:MM] Sender: msg` and multiline exports."""
    results: list[tuple[str, str, str]] = []
    cur_ts: str | None = None
    cur_sender: str | None = None
    cur_lines: list[str] = []

    def flush() -> None:
        nonlocal cur_ts, cur_sender, cur_lines
        if cur_ts is not None and cur_sender is not None and not is_pseudo_sender(cur_sender):
            body = "\n".join(cur_lines).strip()
            results.append((cur_ts, cur_sender, body))
        cur_ts, cur_sender, cur_lines = None, None, []

    for raw_line in raw_text.splitlines():
        line = raw_line.rstrip("\r")
        m1 = LINE_HEADER_RE.match(line)
        if m1:
            flush()
            cur_ts = m1.group(1)
            cur_sender = m1.group(2).strip()
            cur_lines = [m1.group(3)]
            continue
        m2 = ALT_HEADER_RE.match(line)
        if m2 and ":" not in m2.group(2):
            flush()
            cur_ts = m2.group(1)
            cur_sender = m2.group(2).strip()
            cur_lines = []
            continue
        if cur_ts is not None:
            cur_lines.append(line)
    flush()
    return results


def parse_account_specs(specs: list[str]) -> list[tuple[str, list[str]]]:
    """Parse `--account` specs like `main=Alice,我` or `Alice` into `(label, [patterns])`."""
    parsed: list[tuple[str, list[str]]] = []
    for raw in specs:
        if "=" in raw:
            label, rhs = raw.split("=", 1)
            label = label.strip()
            patterns = [p.strip() for p in rhs.split(",") if p.strip()]
        else:
            label = raw.strip()
            patterns = [p.strip() for p in raw.split(",") if p.strip()]
        if not label or not patterns:
            raise ValueError(f"Invalid --account specification: {raw!r}")
        parsed.append((label, patterns))
    return parsed


def parse_chat_specs(specs: list[str]) -> list[tuple[str, str]]:
    """Parse `--chat` specs like `groupA=123456@chatroom` or `AI交流群` into `(label, target)`."""
    parsed: list[tuple[str, str]] = []
    for raw in specs:
        if "=" in raw:
            label, target = raw.split("=", 1)
            label, target = label.strip(), target.strip()
        else:
            label = target = raw.strip()
        if not label or not target:
            raise ValueError(f"Invalid --chat specification: {raw!r}")
        parsed.append((label, target))
    return parsed


def match_account(
    sender: str, account_specs: list[tuple[str, list[str]]], exact: bool = False
) -> str | None:
    """Return matched account label for `sender`, or None if unmatched.

    Priority:
    1. Exact case-insensitive match always wins.
    2. Otherwise (when `exact=False`), longest matching pattern wins so that
       e.g. `alt=AliceAlt` is not shadowed by `main=Alice`.
    If `account_specs` is empty, returns `sender` directly (include all senders).
    """
    if not account_specs:
        return sender
    sender_low = sender.strip().lower()

    # Pass 1: exact match
    for label, patterns in account_specs:
        for pat in patterns:
            if sender_low == pat.lower():
                return label

    if exact:
        return None

    # Pass 2: longest substring match (excluding single-char "我" to prevent false positives)
    best_label: str | None = None
    best_len = -1
    for label, patterns in account_specs:
        for pat in patterns:
            pat_low = pat.lower()
            if pat_low == "我":
                continue
            if pat_low in sender_low and len(pat_low) > best_len:
                best_len = len(pat_low)
                best_label = label
    return best_label


def iter_months(start_date: str, end_date: str) -> list[tuple[str, str, str]]:
    """Generate `(YYYY-MM, slice_start, slice_end)` inclusive monthly windows."""
    start = dt.date.fromisoformat(start_date)
    end = dt.date.fromisoformat(end_date)
    if end < start:
        raise ValueError(f"end_date ({end_date}) is earlier than start_date ({start_date})")
    windows: list[tuple[str, str, str]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        last_day = calendar.monthrange(year, month)[1]
        m_start = max(start, dt.date(year, month, 1))
        m_end = min(end, dt.date(year, month, last_day))
        windows.append(
            (
                f"{year:04d}-{month:02d}",
                f"{m_start.isoformat()} 00:00:00",
                f"{m_end.isoformat()} 23:59:59",
            )
        )
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return windows


def check_dir_readable(path: pathlib.Path) -> tuple[bool, str]:
    """Check whether a directory exists and can be listed (detects macOS TCC blocks)."""
    if not path.exists():
        return False, "not_found"
    try:
        next(os.scandir(path), None)
        return True, "ok"
    except PermissionError as exc:
        return False, f"permission_denied: {exc}"
    except OSError as exc:
        return False, f"os_error: {exc}"


def load_wechat_cli_config(cli_dir: pathlib.Path) -> tuple[dict[str, Any] | None, str | None]:
    cfg_path = cli_dir / "config.json"
    if not cfg_path.exists():
        return None, f"config.json not found at {cfg_path}"
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, "config.json root is not a JSON object"
        return data, None
    except Exception as exc:
        return None, f"Failed to parse config.json: {exc}"


def ensure_private_dir(path: pathlib.Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def setup_mirror_home(
    source_cli_dir: pathlib.Path, mirror_root: pathlib.Path
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """Create isolated mirror_home/.wechat-cli with config.json pointing to db_mirror."""
    ensure_private_dir(mirror_root)
    db_mirror = mirror_root / "db_mirror"
    mirror_home = mirror_root / "home"
    mirror_cli_dir = mirror_home / ".wechat-cli"
    ensure_private_dir(db_mirror)
    ensure_private_dir(mirror_cli_dir)

    src_keys = source_cli_dir / "all_keys.json"
    dst_keys = mirror_cli_dir / "all_keys.json"
    if not src_keys.exists():
        raise FileNotFoundError(
            f"Missing {src_keys}. Run `wechat-cli init` first while WeChat is logged in."
        )
    shutil.copy2(src_keys, dst_keys)
    if os.name == "posix":
        os.chmod(dst_keys, stat.S_IRUSR | stat.S_IWUSR)

    cfg = {"db_dir": str(db_mirror)}
    cfg_path = mirror_cli_dir / "config.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(cfg_path, stat.S_IRUSR | stat.S_IWUSR)

    return db_mirror, mirror_home, cfg_path


def sync_db_mirror(
    source_cli_dir: pathlib.Path,
    mirror_root: pathlib.Path,
    max_age_min: float = 30.0,
    force: bool = False,
) -> dict[str, Any]:
    """Read-only sync of live WeChat db_storage into isolated local mirror."""
    cfg, err = load_wechat_cli_config(source_cli_dir)
    if err or not cfg or not cfg.get("db_dir"):
        raise RuntimeError(
            f"Invalid wechat-cli config ({err or 'missing db_dir'}). Run `wechat-cli init` first."
        )
    live_db = pathlib.Path(str(cfg["db_dir"])).expanduser()
    readable, reason = check_dir_readable(live_db)
    if not readable:
        raise PermissionError(
            f"Cannot read WeChat db_dir ({live_db}): {reason}. "
            "On macOS, grant Full Disk Access to your Agent/Terminal app and retry."
        )

    db_mirror, mirror_home, mirror_cfg = setup_mirror_home(source_cli_dir, mirror_root)
    marker = mirror_root / ".last_sync"
    now = time.time()

    if not force and max_age_min > 0 and marker.exists():
        age_min = (now - marker.stat().st_mtime) / 60.0
        if age_min <= max_age_min and any(db_mirror.iterdir()):
            return {
                "synced": False,
                "cached": True,
                "age_minutes": round(age_min, 2),
                "mirror_db": str(db_mirror),
                "mirror_config": str(mirror_cfg),
                "mirror_home": str(mirror_home),
            }

    method = "shutil"
    if os.name == "posix" and shutil.which("rsync"):
        method = "rsync"
        cmd = ["rsync", "-a", "--delete", f"{str(live_db).rstrip('/')}/", f"{str(db_mirror).rstrip('/')}/"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if res.returncode != 0:
            raise RuntimeError(f"rsync failed (exit {res.returncode}): {res.stderr.strip()}")
    elif os.name == "nt" and shutil.which("robocopy"):
        method = "robocopy"
        cmd = ["robocopy", str(live_db), str(db_mirror), "/MIR", "/R:2", "/W:2", "/NFL", "/NDL", "/NJH", "/NJS"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        # robocopy exit codes 0-7 indicate success / files copied
        if res.returncode >= 8:
            raise RuntimeError(f"robocopy failed (exit {res.returncode}): {res.stderr.strip() or res.stdout.strip()}")
    else:
        if db_mirror.exists():
            shutil.rmtree(db_mirror)
        shutil.copytree(live_db, db_mirror)

    marker.write_text(dt.datetime.now().isoformat(timespec="seconds") + "\n", encoding="utf-8")
    return {
        "synced": True,
        "cached": False,
        "method": method,
        "synced_at": dt.datetime.now().isoformat(timespec="seconds"),
        "mirror_db": str(db_mirror),
        "mirror_config": str(mirror_cfg),
        "mirror_home": str(mirror_home),
    }


def run_wechat_cli_on_mirror(
    mirror_root: pathlib.Path, cli_args: list[str], timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    """Execute `wechat-cli` pinned to the isolated mirror home and mirror config."""
    wechat_bin = shutil.which("wechat-cli")
    if not wechat_bin:
        raise FileNotFoundError(
            "`wechat-cli` not found in PATH. Install via: npm install -g @canghe_ai/wechat-cli"
        )
    mirror_home = mirror_root / "home"
    mirror_cfg = mirror_home / ".wechat-cli" / "config.json"
    if not mirror_cfg.exists():
        raise FileNotFoundError(
            f"Mirror not initialized at {mirror_cfg}. Run `sync` subcommand first."
        )
    env = os.environ.copy()
    env["HOME"] = str(mirror_home)
    if os.name == "nt":
        env["USERPROFILE"] = str(mirror_home)
    cmd = [wechat_bin, "--config", str(mirror_cfg), *cli_args]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)


def build_records(
    raw_items: Iterable[tuple[str, str, str, str]],
    account_specs: list[tuple[str, list[str]]],
    exact_account: bool = False,
) -> list[MessageRecord]:
    """Filter by account specs, normalize timestamps, clean text, and deduplicate."""
    seen: set[tuple[str, str, str, str]] = set()
    records: list[MessageRecord] = []
    for chat_label, ts_raw, sender, text in raw_items:
        if is_pseudo_sender(sender):
            continue
        account_label = match_account(sender, account_specs, exact=exact_account)
        if account_label is None:
            continue
        try:
            norm_ts, month, hour = normalize_timestamp(ts_raw)
        except ValueError:
            continue
        dedup_key = (chat_label, norm_ts, account_label, text)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        pure, is_media_only = clean_pure_text(text)
        records.append(
            MessageRecord(
                chat=chat_label,
                timestamp=norm_ts,
                month=month,
                hour=hour,
                sender=sender,
                account=account_label,
                text=text,
                pure_text=pure,
                is_media_only=is_media_only,
            )
        )
    records.sort(key=lambda r: (r.timestamp, r.chat, r.account))
    return records


def is_high_signal_message(
    rec: MessageRecord,
    min_long_len: int = 28,
    min_signal_len: int = 12,
    signal_words: tuple[str, ...] = DEFAULT_SIGNAL_WORDS,
) -> bool:
    """Keep substantive text while stripping stickers, links-only, and low-signal filler."""
    if rec.is_media_only:
        return False
    n = len(rec.pure_text)
    if n >= min_long_len:
        return True
    if n >= min_signal_len and any(w in rec.pure_text for w in signal_words):
        return True
    return False


def compute_quantitative_summary(
    records: list[MessageRecord],
    themes: dict[str, list[str]],
    long_threshold: int = 30,
) -> dict[str, Any]:
    """Compute monthly, per-chat, per-account, late-night, length, and theme matrices."""
    total = len(records)
    if total == 0:
        return {
            "total_messages": 0,
            "observed_span": None,
            "chats": {},
            "accounts": {},
            "months": {},
            "themes_by_month": {},
        }

    pure_records = [r for r in records if not r.is_media_only]
    late_night = [r for r in records if 0 <= r.hour < 6]
    long_msgs = [r for r in pure_records if len(r.pure_text) >= long_threshold]

    def summarize_bucket(bucket: list[MessageRecord]) -> dict[str, Any]:
        n_all = len(bucket)
        p_list = [r for r in bucket if not r.is_media_only]
        n_pure = len(p_list)
        n_long = sum(1 for r in p_list if len(r.pure_text) >= long_threshold)
        n_late = sum(1 for r in bucket if 0 <= r.hour < 6)
        avg_len = round(sum(len(r.pure_text) for r in p_list) / n_pure, 1) if n_pure else 0.0
        return {
            "total": n_all,
            "pure_text": n_pure,
            "media_or_empty": n_all - n_pure,
            "long_messages": n_long,
            "long_ratio_pct": round(100.0 * n_long / n_pure, 1) if n_pure else 0.0,
            "avg_pure_len": avg_len,
            "late_night_0_5": n_late,
            "late_night_pct": round(100.0 * n_late / n_all, 1) if n_all else 0.0,
        }

    by_chat: dict[str, list[MessageRecord]] = defaultdict(list)
    by_account: dict[str, list[MessageRecord]] = defaultdict(list)
    by_month: dict[str, list[MessageRecord]] = defaultdict(list)
    hour_hist: Counter[int] = Counter()

    for r in records:
        by_chat[r.chat].append(r)
        by_account[r.account].append(r)
        by_month[r.month].append(r)
        hour_hist[r.hour] += 1

    themes_by_month: dict[str, dict[str, int]] = {}
    for month in sorted(by_month):
        month_recs = by_month[month]
        row: dict[str, int] = {}
        for theme_name, keywords in themes.items():
            kw_low = [k.lower() for k in keywords if k]
            hits = sum(
                1
                for r in month_recs
                if not r.is_media_only and any(k in r.pure_text.lower() for k in kw_low)
            )
            row[theme_name] = hits
        themes_by_month[month] = row

    return {
        "total_messages": total,
        "observed_span": {
            "first_timestamp": records[0].timestamp,
            "last_timestamp": records[-1].timestamp,
            "distinct_months": len(by_month),
        },
        "overall": {
            "pure_text": len(pure_records),
            "long_threshold": long_threshold,
            "long_messages": len(long_msgs),
            "long_ratio_pct": round(100.0 * len(long_msgs) / len(pure_records), 1) if pure_records else 0.0,
            "avg_pure_len": round(sum(len(r.pure_text) for r in pure_records) / len(pure_records), 1)
            if pure_records
            else 0.0,
            "late_night_0_5": len(late_night),
            "late_night_pct": round(100.0 * len(late_night) / total, 1),
        },
        "hour_distribution": {f"{h:02d}": hour_hist.get(h, 0) for h in range(24)},
        "chats": {k: summarize_bucket(v) for k, v in sorted(by_chat.items())},
        "accounts": {
            k: {
                **summarize_bucket(v),
                "share_pct": round(100.0 * len(v) / total, 1),
            }
            for k, v in sorted(by_account.items())
        },
        "months": {m: summarize_bucket(by_month[m]) for m in sorted(by_month)},
        "themes_by_month": themes_by_month,
    }


def render_quant_markdown(summary: dict[str, Any], warnings: list[str] | None = None) -> str:
    """Render quantitative summary into clean Markdown tables for agents and humans."""
    lines = ["# 聊天记录定量分析摘要", ""]
    if summary["total_messages"] == 0:
        lines.append("未匹配到任何消息记录，请检查群名/群ID、账号关键词与起止时间。")
        return "\n".join(lines) + "\n"

    span = summary["observed_span"]
    ov = summary["overall"]
    lines.extend(
        [
            "## 1. 数据边界与总览",
            "",
            f"- 实际观测时间范围：`{span['first_timestamp']}` 至 `{span['last_timestamp']}`（共 {span['distinct_months']} 个自然月）",
            f"- 总消息数：{summary['total_messages']} 条（纯文本 {ov['pure_text']} 条）",
            f"- 长消息（纯文本 >= {ov['long_threshold']} 字）：{ov['long_messages']} 条（占纯文本 {ov['long_ratio_pct']}%）",
            f"- 纯文本平均字数：{ov['avg_pure_len']} 字",
            f"- 深夜发言（00:00–05:59）：{ov['late_night_0_5']} 条（占总发言 {ov['late_night_pct']}%）",
            "",
        ]
    )

    if warnings:
        lines.append("## 数据完整性提醒")
        lines.append("")
        for w in warnings:
            lines.append(f"- {w}")
        lines.append("")

    lines.extend(
        [
            "## 2. 按群聊/会话对比",
            "",
            "| 会话标签 | 总消息 | 纯文本 | 长消息数 | 长消息占比 | 均长(字) | 深夜(0-5点) | 深夜占比 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for name, s in summary["chats"].items():
        lines.append(
            f"| {name} | {s['total']} | {s['pure_text']} | {s['long_messages']} | "
            f"{s['long_ratio_pct']}% | {s['avg_pure_len']} | {s['late_night_0_5']} | {s['late_night_pct']}% |"
        )
    lines.append("")

    lines.extend(
        [
            "## 3. 按账号/发言人对比（含双人私聊/群成员对照）",
            "",
            "| 账号/发言人 | 总消息 | 发言占比 | 纯文本 | 长消息数 | 长消息占比 | 均长(字) | 深夜(0-5点) | 深夜占比 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for name, s in summary["accounts"].items():
        lines.append(
            f"| {name} | {s['total']} | {s.get('share_pct', 0.0)}% | {s['pure_text']} | {s['long_messages']} | "
            f"{s['long_ratio_pct']}% | {s['avg_pure_len']} | {s['late_night_0_5']} | {s['late_night_pct']}% |"
        )
    lines.append("")

    lines.extend(
        [
            "## 4. 按自然月变化趋势",
            "",
            "| 月份 | 总消息 | 纯文本 | 长消息数 | 长消息占比 | 均长(字) | 深夜(0-5点) | 深夜占比 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for m, s in summary["months"].items():
        lines.append(
            f"| {m} | {s['total']} | {s['pure_text']} | {s['long_messages']} | "
            f"{s['long_ratio_pct']}% | {s['avg_pure_len']} | {s['late_night_0_5']} | {s['late_night_pct']}% |"
        )
    lines.append("")

    themes_by_month = summary.get("themes_by_month") or {}
    if themes_by_month:
        theme_names = list(next(iter(themes_by_month.values())).keys())
        lines.append("## 5. 主题关键词按月命中频次")
        lines.append("")
        lines.append("| 月份 | " + " | ".join(theme_names) + " |")
        lines.append("|---|" + "|".join(["---:"] * len(theme_names)) + "|")
        for m, row in themes_by_month.items():
            vals = " | ".join(str(row[t]) for t in theme_names)
            lines.append(f"| {m} | {vals} |")
        lines.append("")

    return "\n".join(lines)


def write_outputs(
    output_dir: pathlib.Path,
    records: list[MessageRecord],
    themes: dict[str, list[str]],
    warnings: list[str],
    min_long_len: int = 28,
    min_signal_len: int = 12,
    max_slice_chars: int = 36000,
) -> dict[str, Any]:
    """Write raw_messages.jsonl, quant_summary.{json,md}, monthly high-signal slices, and .gitignore."""
    output_dir.mkdir(parents=True, exist_ok=True)
    slices_dir = output_dir / "slices"
    slices_dir.mkdir(parents=True, exist_ok=True)

    # Protect privacy if user runs inside a git repo
    gitignore_path = output_dir / ".gitignore"
    if not gitignore_path.exists():
        gitignore_path.write_text(
            "# Auto-generated privacy guard: never commit personal chat logs\n"
            "raw_messages.jsonl\n"
            "slices/\n",
            encoding="utf-8",
        )

    raw_path = output_dir / "raw_messages.jsonl"
    with raw_path.open("w", encoding="utf-8") as fh:
        for r in records:
            fh.write(
                json.dumps(
                    {
                        "chat": r.chat,
                        "timestamp": r.timestamp,
                        "month": r.month,
                        "hour": r.hour,
                        "sender": r.sender,
                        "account": r.account,
                        "text": r.text,
                        "pure_text": r.pure_text,
                        "is_media_only": r.is_media_only,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    summary = compute_quantitative_summary(records, themes=themes)
    quant_json = output_dir / "quant_summary.json"
    quant_md = output_dir / "quant_summary.md"
    quant_json.write_text(
        json.dumps({"summary": summary, "warnings": warnings}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    quant_md.write_text(render_quant_markdown(summary, warnings=warnings), encoding="utf-8")

    # Build monthly high-signal slices
    by_month: dict[str, list[MessageRecord]] = defaultdict(list)
    for r in records:
        by_month[r.month].append(r)

    slice_manifest: list[dict[str, Any]] = []
    for month in sorted(by_month):
        month_recs = by_month[month]
        high_signal = [
            r
            for r in month_recs
            if is_high_signal_message(r, min_long_len=min_long_len, min_signal_len=min_signal_len)
        ]
        header = (
            f"# {month} 高信号发言切片\n"
            f"# 当月总消息: {len(month_recs)} | 筛选后高信号: {len(high_signal)} | "
            f"实际起止: {month_recs[0].timestamp} ~ {month_recs[-1].timestamp}\n\n"
        )
        lines: list[str] = [header]
        char_count = len(header)
        truncated = 0
        for r in high_signal:
            one_line = re.sub(r"\s+", " ", r.text).strip()
            entry = f"[{r.timestamp}] [{r.chat}|{r.account}] {one_line}\n"
            if max_slice_chars > 0 and char_count + len(entry) > max_slice_chars:
                truncated += 1
                continue
            lines.append(entry)
            char_count += len(entry)

        if truncated > 0:
            lines.append(
                f"\n# [提示] 为控制单月切片在 {max_slice_chars} 字符以内，另有 {truncated} 条高信号消息未展开；"
                "如需全量可查阅 raw_messages.jsonl 或调大 --max-slice-chars。\n"
            )
        slice_path = slices_dir / f"month_{month}.txt"
        slice_path.write_text("".join(lines), encoding="utf-8")
        slice_manifest.append(
            {
                "month": month,
                "path": str(slice_path),
                "total_in_month": len(month_recs),
                "high_signal_count": len(high_signal),
                "truncated_count": truncated,
                "chars": char_count,
            }
        )

    return {
        "output_dir": str(output_dir),
        "raw_messages": str(raw_path),
        "quant_summary_json": str(quant_json),
        "quant_summary_md": str(quant_md),
        "slices": slice_manifest,
        "total_records": len(records),
        "warnings": warnings,
    }


def load_themes(themes_json: str | None) -> dict[str, list[str]]:
    if not themes_json:
        return DEFAULT_THEMES
    path = pathlib.Path(themes_json).expanduser()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("themes JSON must be an object mapping theme_name -> list[str]")
    cleaned: dict[str, list[str]] = {}
    for k, v in data.items():
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            cleaned[str(k)] = v
    if not cleaned:
        raise ValueError("themes JSON contained no valid string-list categories")
    return cleaned


def cmd_doctor(args: argparse.Namespace) -> int:
    """Diagnose local environment, wechat-cli init state, and macOS TCC readability."""
    sys_name = platform.system()
    node_bin = shutil.which("node")
    npm_bin = shutil.which("npm")
    wcli_bin = shutil.which("wechat-cli")
    cli_dir = pathlib.Path(args.cli_dir).expanduser()
    cfg, cfg_err = load_wechat_cli_config(cli_dir)
    keys_exists = (cli_dir / "all_keys.json").exists()

    wcli_version = None
    if wcli_bin:
        try:
            res = subprocess.run([wcli_bin, "--version"], capture_output=True, text=True, timeout=15)
            wcli_version = (res.stdout or res.stderr).strip()
        except Exception as exc:
            wcli_version = f"error: {exc}"

    db_dir_str = str(cfg.get("db_dir")) if (cfg and cfg.get("db_dir")) else None
    db_readable = False
    db_status = "config_missing"
    if db_dir_str:
        db_readable, db_status = check_dir_readable(pathlib.Path(db_dir_str).expanduser())

    actions: list[str] = []
    if not node_bin:
        actions.append("Install Node.js (>=14): https://nodejs.org/ or `brew install node`")
    if not wcli_bin:
        actions.append("Install wechat-cli: `npm install -g @canghe_ai/wechat-cli`")
    if not cfg or not keys_exists:
        actions.append("Open & log in to WeChat Desktop, then run `wechat-cli init` to extract local keys.")
    if db_dir_str and not db_readable:
        if sys_name == "Darwin" and "permission_denied" in db_status:
            actions.append(
                "macOS TCC blocked access to WeChat container. Grant Full Disk Access to your Agent/Terminal app "
                "in System Settings -> Privacy & Security -> Full Disk Access, then restart the app if prompted."
            )
            if args.open_fda:
                subprocess.run(
                    ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"],
                    check=False,
                )
        else:
            actions.append(f"Check WeChat db_dir path accessibility ({db_status}).")

    report = {
        "os": sys_name,
        "python": platform.python_version(),
        "node_installed": bool(node_bin),
        "npm_installed": bool(npm_bin),
        "wechat_cli_installed": bool(wcli_bin),
        "wechat_cli_version": wcli_version,
        "config_exists": cfg is not None,
        "config_error": cfg_err,
        "keys_file_exists": keys_exists,
        "db_dir_configured": bool(db_dir_str),
        "db_dir_readable": db_readable,
        "db_dir_status": db_status,
        "ready_to_sync": bool(wcli_bin and cfg and keys_exists and db_readable),
        "next_actions": actions,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready_to_sync"] else 2


def cmd_sync(args: argparse.Namespace) -> int:
    cli_dir = pathlib.Path(args.cli_dir).expanduser()
    mirror_root = pathlib.Path(args.mirror_root).expanduser()
    try:
        result = sync_db_mirror(
            source_cli_dir=cli_dir,
            mirror_root=mirror_root,
            max_age_min=args.max_age_min,
            force=args.force,
        )
    except PermissionError as exc:
        print(json.dumps({"ok": False, "error": "permission_denied", "detail": str(exc)}, ensure_ascii=False, indent=2))
        if platform.system() == "Darwin" and args.open_fda:
            subprocess.run(
                ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"],
                check=False,
            )
        return 3
    except Exception as exc:
        print(json.dumps({"ok": False, "error": "sync_failed", "detail": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    mirror_root = pathlib.Path(args.mirror_root).expanduser()
    if args.sync_first:
        sync_db_mirror(pathlib.Path(args.cli_dir).expanduser(), mirror_root, max_age_min=args.max_age_min)

    if args.chat:
        res = run_wechat_cli_on_mirror(mirror_root, ["members", args.chat, "--format", "json"])
        if res.returncode != 0:
            print(res.stderr.strip() or res.stdout.strip(), file=sys.stderr)
            return res.returncode
        data = json.loads(res.stdout)
        members = data.get("members", []) if isinstance(data, dict) else data
        if args.member_query:
            q = args.member_query.lower()
            members = [
                m
                for m in members
                if any(
                    q in str(m.get(k, "")).lower()
                    for k in ("display_name", "nick_name", "remark", "username")
                )
            ]
        out = {
            "group": data.get("group") if isinstance(data, dict) else args.chat,
            "username": data.get("username") if isinstance(data, dict) else None,
            "matched_count": len(members),
            "members": members[: args.limit],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    res = run_wechat_cli_on_mirror(
        mirror_root, ["sessions", "--limit", str(args.limit), "--format", "json"]
    )
    if res.returncode != 0:
        print(res.stderr.strip() or res.stdout.strip(), file=sys.stderr)
        return res.returncode
    sessions = json.loads(res.stdout)
    if args.groups_only:
        sessions = [s for s in sessions if s.get("is_group")]
    if args.query:
        q = args.query.lower()
        sessions = [
            s
            for s in sessions
            if q in str(s.get("chat", "")).lower() or q in str(s.get("username", "")).lower()
        ]
    compact = [
        {
            "chat": s.get("chat"),
            "username": s.get("username"),
            "is_group": s.get("is_group"),
            "last_time": s.get("time"),
        }
        for s in sessions
    ]
    print(json.dumps({"count": len(compact), "sessions": compact}, ensure_ascii=False, indent=2))
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    mirror_root = pathlib.Path(args.mirror_root).expanduser()
    if not args.skip_sync:
        sync_db_mirror(
            pathlib.Path(args.cli_dir).expanduser(),
            mirror_root,
            max_age_min=0 if args.force_sync else args.max_age_min,
            force=args.force_sync,
        )

    chat_specs = parse_chat_specs(args.chat)
    account_specs = parse_account_specs(args.account) if args.account else []
    themes = load_themes(args.themes_json)
    windows = iter_months(args.start_date, args.end_date)

    raw_items: list[tuple[str, str, str, str]] = []
    warnings: list[str] = []

    for chat_label, chat_target in chat_specs:
        for month, start_ts, end_ts in windows:
            cli_args = [
                "history",
                chat_target,
                "--start-time",
                start_ts,
                "--end-time",
                end_ts,
                "--limit",
                str(args.month_limit),
                "--format",
                "json",
            ]
            res = run_wechat_cli_on_mirror(mirror_root, cli_args, timeout=180)
            if res.returncode != 0:
                warnings.append(
                    f"[{chat_label} {month}] wechat-cli exit {res.returncode}: {(res.stderr or res.stdout).strip()[:160]}"
                )
                continue
            try:
                payload = json.loads(res.stdout)
            except json.JSONDecodeError as exc:
                warnings.append(f"[{chat_label} {month}] JSON parse error: {exc}")
                continue
            msgs = payload.get("messages", []) if isinstance(payload, dict) else payload
            if len(msgs) >= args.month_limit:
                warnings.append(
                    f"[{chat_label} {month}] Returned {len(msgs)} messages (hit --month-limit={args.month_limit}); "
                    "consider raising --month-limit or splitting this month by half-month."
                )
            for item in msgs:
                parsed = parse_wechat_cli_message_item(item)
                if parsed is not None:
                    ts, sender, text = parsed
                    raw_items.append((chat_label, ts, sender, text))

    records = build_records(raw_items, account_specs=account_specs, exact_account=args.exact_account)
    if records:
        first_day = records[0].timestamp[:10]
        if first_day > args.start_date:
            warnings.append(
                f"请求起点为 {args.start_date}，但本机数据库最早仅存 {first_day} 的发言（常见于新设备首次登录时间较晚），"
                "请勿对缺失月份做推测或脑补。"
            )

    manifest = write_outputs(
        output_dir=pathlib.Path(args.output_dir).expanduser(),
        records=records,
        themes=themes,
        warnings=warnings,
        min_long_len=args.min_long_len,
        min_signal_len=args.min_signal_len,
        max_slice_chars=args.max_slice_chars,
    )
    print(json.dumps({"ok": True, **manifest}, ensure_ascii=False, indent=2))
    return 0


def cmd_parse_txt(args: argparse.Namespace) -> int:
    """Offline fallback: parse already-exported .txt/.csv/.jsonl files into the same quant + slice outputs."""
    account_specs = parse_account_specs(args.account) if args.account else []
    themes = load_themes(args.themes_json)
    raw_items: list[tuple[str, str, str, str]] = []
    warnings: list[str] = []

    for spec in args.input:
        if "=" in spec:
            chat_label, path_str = spec.split("=", 1)
            chat_label = chat_label.strip()
            path = pathlib.Path(path_str.strip()).expanduser()
        else:
            path = pathlib.Path(spec.strip()).expanduser()
            chat_label = path.stem

        if not path.exists():
            warnings.append(f"Input file not found: {path}")
            continue

        suffix = path.suffix.lower()
        if suffix == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                for row in reader:
                    ts = row.get("timestamp") or row.get("time") or row.get("StrTime") or row.get("CreateTime") or ""
                    sender = row.get("sender") or row.get("NickName") or row.get("nick_name") or row.get("author") or ""
                    text = row.get("text") or row.get("content") or row.get("StrContent") or row.get("message") or ""
                    if ts and sender:
                        raw_items.append((chat_label, ts.strip(), sender.strip(), text.strip()))
        elif suffix == ".jsonl":
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                parsed = parse_wechat_cli_message_item(obj)
                if parsed:
                    raw_items.append((chat_label, parsed[0], parsed[1], parsed[2]))
        else:
            parsed_lines = parse_plain_text_stream(path.read_text(encoding="utf-8", errors="replace"))
            for ts, sender, text in parsed_lines:
                raw_items.append((chat_label, ts, sender, text))

    records = build_records(raw_items, account_specs=account_specs, exact_account=args.exact_account)
    if args.start_date:
        records = [r for r in records if r.timestamp[:10] >= args.start_date]
    if args.end_date:
        records = [r for r in records if r.timestamp[:10] <= args.end_date]

    manifest = write_outputs(
        output_dir=pathlib.Path(args.output_dir).expanduser(),
        records=records,
        themes=themes,
        warnings=warnings,
        min_long_len=args.min_long_len,
        min_signal_len=args.min_signal_len,
        max_slice_chars=args.max_slice_chars,
    )
    print(json.dumps({"ok": True, **manifest}, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wechat_mirror_extract.py",
        description="Safe read-only WeChat mirror sync, discovery, quantitative extraction, and monthly slicing.",
    )
    parser.add_argument(
        "--cli-dir",
        default=str(DEFAULT_WECHAT_CLI_DIR),
        help="Path to wechat-cli config directory (default: ~/.wechat-cli)",
    )
    parser.add_argument(
        "--mirror-root",
        default=str(DEFAULT_MIRROR_ROOT),
        help="Isolated local mirror root (default: ~/.wechat-thought-review/mirror)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check environment, wechat-cli init, and macOS Full Disk Access.")
    p_doc.add_argument("--open-fda", action="store_true", help="Open macOS Full Disk Access pane if blocked.")
    p_doc.set_defaults(func=cmd_doctor)

    p_sync = sub.add_parser("sync", help="Safely mirror live WeChat db_storage into isolated local mirror.")
    p_sync.add_argument("--max-age-min", type=float, default=30.0, help="Reuse mirror if newer than N minutes (0=always sync).")
    p_sync.add_argument("--force", action="store_true", help="Force immediate mirror refresh.")
    p_sync.add_argument("--open-fda", action="store_true", help="Open macOS Full Disk Access pane if blocked.")
    p_sync.set_defaults(func=cmd_sync)

    p_disc = sub.add_parser("discover", help="List sessions or group members from the mirror.")
    p_disc.add_argument("--sync-first", action="store_true", help="Refresh mirror before querying.")
    p_disc.add_argument("--max-age-min", type=float, default=30.0, help="Cache max age when --sync-first is set.")
    p_disc.add_argument("--query", help="Filter sessions by chat name or username substring.")
    p_disc.add_argument("--groups-only", action="store_true", help="List only group chats.")
    p_disc.add_argument("--chat", help="Inspect members of a specific group (name or xxx@chatroom).")
    p_disc.add_argument("--member-query", help="Filter group members by nickname/remark/username substring.")
    p_disc.add_argument("--limit", type=int, default=80, help="Maximum sessions or members to return.")
    p_disc.set_defaults(func=cmd_discover)

    p_ext = sub.add_parser("extract", help="Extract multi-chat / multi-account messages, stats, and monthly slices.")
    p_ext.add_argument("--chat", action="append", required=True, help="Target chat: `label=chat_id_or_name` or `chat_name` (repeatable).")
    p_ext.add_argument("--account", action="append", default=[], help="Target sender filter: `label=nick1,nick2` (repeatable; omit for all).")
    p_ext.add_argument("--exact-account", action="store_true", help="Require exact nickname match instead of substring.")
    p_ext.add_argument("--start-date", required=True, help="Start date YYYY-MM-DD (inclusive).")
    p_ext.add_argument("--end-date", default=dt.date.today().isoformat(), help="End date YYYY-MM-DD (inclusive, default today).")
    p_ext.add_argument("--output-dir", required=True, help="Output directory for JSONL, quant summary, and monthly slices.")
    p_ext.add_argument("--themes-json", help="Optional custom theme keyword dictionary JSON path.")
    p_ext.add_argument("--month-limit", type=int, default=25000, help="Max messages requested per chat per month.")
    p_ext.add_argument("--min-long-len", type=int, default=28, help="Min pure-text length kept unconditionally in slices.")
    p_ext.add_argument("--min-signal-len", type=int, default=12, help="Min pure-text length kept when signal words match.")
    p_ext.add_argument("--max-slice-chars", type=int, default=36000, help="Max chars per monthly slice file (0=unlimited).")
    p_ext.add_argument("--max-age-min", type=float, default=30.0, help="Mirror reuse window in minutes.")
    p_ext.add_argument("--force-sync", action="store_true", help="Force fresh mirror sync before extraction.")
    p_ext.add_argument("--skip-sync", action="store_true", help="Read existing mirror without touching live db_dir.")
    p_ext.set_defaults(func=cmd_extract)

    p_txt = sub.add_parser("parse-txt", help="Offline fallback: compute quant stats & monthly slices from exported txt/csv/jsonl.")
    p_txt.add_argument("--input", action="append", required=True, help="Input file: `label=/path/to/file.txt` or `/path/to/file.txt` (repeatable).")
    p_txt.add_argument("--account", action="append", default=[], help="Target sender filter: `label=nick1,nick2` (repeatable).")
    p_txt.add_argument("--exact-account", action="store_true", help="Require exact nickname match.")
    p_txt.add_argument("--start-date", help="Optional start date YYYY-MM-DD.")
    p_txt.add_argument("--end-date", help="Optional end date YYYY-MM-DD.")
    p_txt.add_argument("--output-dir", required=True, help="Output directory.")
    p_txt.add_argument("--themes-json", help="Optional custom theme keyword dictionary JSON path.")
    p_txt.add_argument("--min-long-len", type=int, default=28)
    p_txt.add_argument("--min-signal-len", type=int, default=12)
    p_txt.add_argument("--max-slice-chars", type=int, default=36000)
    p_txt.set_defaults(func=cmd_parse_txt)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
