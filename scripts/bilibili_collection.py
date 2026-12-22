#!/usr/bin/env python3
"""通用 B 站视频合集（season）RSS 2.0 生成器。

对照 DIYgod/RSSHub 的 `lib/routes/bilibili/user-collection.ts` 移植，
支持通过参数为任意 UP 主 uid / 合集 sid 生成全量 RSS。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import random
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from email.utils import formatdate

BVID_TIME = 1_589_990_400

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = 30
PAGE_SIZE = 30
MAX_PAGES = 20


def _random_hex_upper(length: int) -> str:
    return "".join(random.choice("0123456789ABCDEF") for _ in range(length))


def lsid() -> str:
    now_ms = int(time.time() * 1000)
    return f"{_random_hex_upper(8)}_{now_ms:X}"


def _uuid() -> str:
    now_ms = int(time.time() * 1000)
    suffix = f"{now_ms % 100000:05d}infoc"
    return (
        f"{_random_hex_upper(8)}-{_random_hex_upper(4)}-{_random_hex_upper(4)}-"
        f"{_random_hex_upper(4)}-{_random_hex_upper(12)}{suffix}"
    )


def hexsign(ts: int) -> str:
    key = "".join(chr(ord(c) - 1) for c in "YhxToH[2q").encode()
    return hmac.new(key, f"ts{ts}".encode(), hashlib.sha256).hexdigest()


def bvid_time_ok(pubdate: int) -> bool:
    return pubdate > BVID_TIME


def request(url: str, *, method: str = "GET", headers: dict | None = None, data: bytes | None = None) -> dict:
    hdrs = {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}: {url}")
        return json.loads(resp.read().decode("utf-8"))


def get_visitor_cookie() -> str:
    referer = {"Referer": "https://www.bilibili.com/"}
    finger = request("https://api.bilibili.com/x/frontend/finger/spi", headers=referer)
    if finger.get("code") not in (0, None):
        raise RuntimeError(f"finger/spi error: {finger.get('code')} {finger.get('message')}")
    spi = finger.get("data") or {}
    buvid3, buvid4 = spi.get("b_3"), spi.get("b_4")
    if not buvid3:
        raise RuntimeError("finger/spi 未返回 buvid3")
    now = int(time.time())
    cookies = [
        f"buvid3={buvid3}",
        f"buvid4={urllib.parse.quote(str(buvid4 or ''), safe='')}",
        f"b_nut={now}",
        f"_uuid={_uuid()}",
        f"b_lsid={lsid()}",
        f"buvid_fp={uuid.uuid4().hex}",
    ]
    try:
        ticket_url = (
            "https://api.bilibili.com/bapis/bilibili.api.ticket.v1.Ticket/GenWebTicket"
            f"?key_id=ec02&hexsign={hexsign(now)}&context%5Bts%5D={now}&csrf="
        )
        ticket_resp = request(
            ticket_url,
            method="POST",
            headers={"Referer": "https://www.bilibili.com/", "Cookie": "; ".join(cookies)},
            data=b"",
        )
        ticket = (ticket_resp.get("data") or {}).get("ticket")
        if ticket:
            exp = int((ticket_resp.get("data") or {}).get("created_at") or now) + int(
                (ticket_resp.get("data") or {}).get("ttl") or 3 * 24 * 3600
            )
            cookies.append(f"bili_ticket={ticket}")
            cookies.append(f"bili_ticket_expires={exp}")
        else:
            print(
                f"warn: GenWebTicket 未返回 ticket: {ticket_resp.get('code')} {ticket_resp.get('message')}",
                file=sys.stderr,
            )
    except Exception as exc:
        print(f"warn: GenWebTicket 失败，仅用 buvid Cookie 继续: {exc}", file=sys.stderr)
    return "; ".join(cookies)


def get_user_card(uid: int, cookie: str) -> tuple[str, str]:
    resp = request(
        f"https://api.bilibili.com/x/web-interface/card?mid={uid}",
        headers={"Referer": f"https://space.bilibili.com/{uid}/", "Cookie": cookie},
    )
    card = (resp.get("data") or {}).get("card") or {}
    if resp.get("code") != 0 or not card.get("name"):
        raise RuntimeError(f"用户信息获取失败: code={resp.get('code')} {resp.get('message')}")
    return card["name"], card.get("face") or ""


def fetch_archives(uid: int, sid: int, collection_link: str, cookie: str) -> tuple[dict, list[dict]]:
    meta: dict = {}
    archives: dict[str, dict] = {}
    page_num = 1
    while page_num <= MAX_PAGES:
        query = urllib.parse.urlencode({
            "mid": uid,
            "season_id": sid,
            "sort_reverse": "false",
            "page_num": page_num,
            "page_size": PAGE_SIZE,
        })
        resp = request(
            f"https://api.bilibili.com/x/polymer/web-space/seasons_archives_list?{query}",
            headers={"Referer": collection_link, "Cookie": cookie},
        )
        if resp.get("code") != 0:
            raise RuntimeError(f"合集接口错误: {resp.get('code')} {resp.get('message')}")
        data = resp.get("data") or {}
        meta = data.get("meta") or meta
        if not data.get("archives") or meta.get("mid") != uid:
            raise RuntimeError(f"合集 {sid} 不存在或不属于 uid {uid}（meta.mid={meta.get('mid')}）")
        page_archives = data.get("archives") or []
        for arc in page_archives:
            bvid = arc.get("bvid")
            if bvid:
                archives[bvid] = arc
        total = int((data.get("page") or {}).get("total") or meta.get("total") or 0)
        if total and len(archives) >= total:
            break
        if len(page_archives) < PAGE_SIZE:
            break
        page_num += 1
        time.sleep(0.3)
    if not archives:
        raise RuntimeError("未取到任何合集视频")
    return meta, list(archives.values())


def esc(text: str | None) -> str:
    if not text:
        return ""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def cdata(text: str) -> str:
    return "<![CDATA[" + (text or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


def render_ugc_description(embed: bool, img: str, description: str, aid, cid, bvid) -> str:
    parts: list[str] = []
    if embed:
        player_url = "https://player.bilibili.com/player.html"
        params = [(k, v) for k, v in (("aid", aid), ("cid", cid), ("bvid", bvid)) if v is not None]
        parts.append(
            f'<iframe width="640" height="360" src="{esc(player_url)}?{esc(urllib.parse.urlencode(params))}" '
            'frameborder="0" allowfullscreen></iframe><br/>'
        )
    if img:
        parts.append(f'<img src="{esc(img.replace("http://", "https://"))}"/><br/>')
    if description:
        parts.append(description)
    return "".join(parts)


def render_item(arc: dict, username: str) -> str:
    aid = arc.get("aid")
    bvid = arc.get("bvid")
    pubdate = int(arc.get("pubdate") or 0)
    link = (
        f"https://www.bilibili.com/video/{bvid}"
        if bvid_time_ok(pubdate) and bvid
        else f"https://www.bilibili.com/video/av{aid}"
    )
    description = render_ugc_description(True, arc.get("pic") or "", "", aid, None, bvid)
    return (
        "    <item>\n"
        f"      <title>{esc(arc.get('title'))}</title>\n"
        f"      <link>{esc(link)}</link>\n"
        f'      <guid isPermaLink="true">{esc(link)}</guid>\n'
        f"      <pubDate>{formatdate(pubdate, usegmt=True)}</pubDate>\n"
        f"      <author>{esc(username)}</author>\n"
        f"      <description>{cdata(description)}</description>\n"
        "    </item>\n"
    )


def build_rss(username: str, face: str, meta: dict, archives: list[dict], collection_link: str, feed_url: str) -> str:
    archives.sort(key=lambda a: int(a.get("pubdate") or 0), reverse=True)
    coll_name = meta.get("title") or meta.get("name") or ""
    title = f"{username} 的 bilibili 合集 {coll_name}".strip()
    description = f"{username} 的 bilibili 合集"
    latest_ts = max((int(a.get("pubdate") or 0) for a in archives), default=0)
    now = formatdate(latest_ts or datetime.now(timezone.utc).timestamp(), usegmt=True)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>\n',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n',
        "  <channel>\n",
        f"    <title>{esc(title)}</title>\n",
        f"    <link>{esc(collection_link)}</link>\n",
        f"    <description>{esc(description)}</description>\n",
        "    <language>zh-CN</language>\n",
        f"    <lastBuildDate>{now}</lastBuildDate>\n",
        f'    <atom:link href="{esc(feed_url)}" rel="self" type="application/rss+xml" />\n',
    ]
    if face:
        parts += [
            "    <image>\n",
            f"      <url>{esc(face)}</url>\n",
            f"      <title>{esc(title)}</title>\n",
            f"      <link>{esc(collection_link)}</link>\n",
            "    </image>\n",
        ]
    parts.extend(render_item(a, username) for a in archives)
    parts.append("  </channel>\n</rss>\n")
    return "".join(parts)


def generate_collection_feed(uid: int, sid: int, feed_url: str, out_path: str) -> bytes:
    collection_link = f"https://space.bilibili.com/{uid}/channel/collectiondetail?sid={sid}"
    cookie = get_visitor_cookie()
    username, face = get_user_card(uid, cookie)
    meta, archives = fetch_archives(uid, sid, collection_link, cookie)
    xml = build_rss(username, face, meta, archives, collection_link, feed_url)
    data = xml.encode("utf-8")
    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, out_path)
    return data
