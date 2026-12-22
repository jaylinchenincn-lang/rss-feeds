#!/usr/bin/env python3
"""通用 RSS/XML 镜像抓取与校验。"""
from __future__ import annotations

import gzip
import html
import os
import re
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _decompress(data: bytes, encoding: str) -> bytes:
    enc = (encoding or "").lower()
    if "gzip" in enc:
        return gzip.decompress(data)
    if "deflate" in enc:
        try:
            return zlib.decompress(data)
        except zlib.error:
            return zlib.decompress(data, -zlib.MAX_WBITS)
    return data


def fetch_mirror(url: str, out_path: str, *, retries: int = 3, timeout: int = 45) -> bytes:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": UA,
                    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Accept-Encoding": "gzip, deflate",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                raw = _decompress(resp.read(), resp.headers.get("Content-Encoding", ""))
            head = raw[:400].decode("utf-8", errors="ignore")
            if not re.search(r"<\?xml|<rss|<feed", head):
                raise RuntimeError("返回内容不是 RSS/XML（可能被盾拦截）")
            if b"<channel>" not in raw and b"<feed" not in raw:
                raise RuntimeError("RSS/Atom 内容缺少 <channel> 或 <feed>")
            out_dir = os.path.dirname(os.path.abspath(out_path))
            os.makedirs(out_dir, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            os.chmod(tmp, 0o644)
            os.replace(tmp, out_path)
            return raw
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(3 * attempt)
    raise RuntimeError(f"镜像抓取失败 ({url}): {last_err}")


_ITEM_RE = re.compile(r"<item\b[^>]*>.*?</item>", re.S | re.I)
_CDATA_RE = re.compile(r"^<!\[CDATA\[(.*)\]\]>$", re.S)


def _extract_tag_text(item_xml: str, tag: str) -> str:
    m = re.search(rf"<{tag}\b[^>]*>(.*?)</{tag}>", item_xml, re.S | re.I)
    if not m:
        return ""
    val = m.group(1).strip()
    cm = _CDATA_RE.match(val)
    if cm:
        return cm.group(1).strip()
    return html.unescape(val).strip()


def _item_key(item_xml: str) -> str:
    for tag in ("guid", "link", "title"):
        val = _extract_tag_text(item_xml, tag)
        if val:
            return f"{tag}:{val}"
    return f"raw:{hash(item_xml)}"


def _item_timestamp(item_xml: str) -> float:
    raw = _extract_tag_text(item_xml, "pubDate") or _extract_tag_text(item_xml, "dc:date")
    if not raw:
        return 0.0
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def merge_rss_items(fresh_raw: bytes, existing_raw: bytes | None, max_items: int) -> bytes:
    """将最新抓取的 RSS <item> 与历史存档合并、去重、按发布时间倒序并截断至 max_items。"""
    fresh_text = fresh_raw.decode("utf-8", errors="replace")
    fresh_items = _ITEM_RE.findall(fresh_text)
    if not fresh_items:
        return fresh_raw

    merged: dict[str, tuple[float, int, str]] = {}
    order = 0

    # 先写入历史条目（同 key 会被最新抓取结果覆盖）
    if existing_raw:
        old_text = existing_raw.decode("utf-8", errors="replace")
        for it in _ITEM_RE.findall(old_text):
            k = _item_key(it)
            merged[k] = (_item_timestamp(it), order, it)
            order += 1

    # 再写入最新抓取条目（保持新鲜度，优先排在同时间戳之前）
    for it in fresh_items:
        k = _item_key(it)
        merged[k] = (_item_timestamp(it), -order - 1, it)
        order += 1

    sorted_items = [
        entry[2]
        for entry in sorted(merged.values(), key=lambda x: (-x[0], x[1]))[:max(1, max_items)]
    ]

    # 保留最新抓取的 XML 声明与 <channel> 头部/尾部
    first_item = _ITEM_RE.search(fresh_text)
    close_ch = fresh_text.rfind("</channel>")
    if not first_item or close_ch == -1 or close_ch < first_item.start():
        return fresh_raw

    prefix = fresh_text[: first_item.start()].rstrip()
    suffix = fresh_text[close_ch:]
    rebuilt = f"{prefix}\n    " + "\n    ".join(sorted_items) + f"\n  {suffix}"
    rebuilt_bytes = rebuilt.encode("utf-8")

    # 写盘前强校验 XML 合法性
    ET.fromstring(rebuilt_bytes)
    return rebuilt_bytes


def fetch_rolling_archive(
    url: str, out_path: str, *, max_items: int = 500, retries: int = 3, timeout: int = 45
) -> bytes:
    """抓取 RSS 并与本地历史存档合并去重，适用于单次条数少、发帖极快的高频论坛源。"""
    existing_raw: bytes | None = None
    if os.path.exists(out_path):
        try:
            with open(out_path, "rb") as f:
                existing_raw = f.read()
        except Exception:
            existing_raw = None

    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": UA,
                    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Accept-Encoding": "gzip, deflate",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                raw = _decompress(resp.read(), resp.headers.get("Content-Encoding", ""))
            head = raw[:400].decode("utf-8", errors="ignore")
            if not re.search(r"<\?xml|<rss|<feed", head):
                raise RuntimeError("返回内容不是 RSS/XML（可能被盾拦截）")
            if b"<channel>" not in raw:
                raise RuntimeError("滚动归档仅支持 RSS 2.0 (<channel>)")

            merged = merge_rss_items(raw, existing_raw, max_items=max_items)
            out_dir = os.path.dirname(os.path.abspath(out_path))
            os.makedirs(out_dir, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(merged)
            os.chmod(tmp, 0o644)
            os.replace(tmp, out_path)
            return merged
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(3 * attempt)
    raise RuntimeError(f"归档抓取失败 ({url}): {last_err}")
