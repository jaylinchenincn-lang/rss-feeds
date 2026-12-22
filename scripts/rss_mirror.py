#!/usr/bin/env python3
"""通用 RSS/XML 镜像抓取与校验。"""
from __future__ import annotations

import gzip
import os
import re
import tempfile
import time
import urllib.request
import zlib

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
