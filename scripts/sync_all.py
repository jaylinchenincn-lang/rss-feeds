#!/usr/bin/env python3
"""统一 RSS 聚合同步脚本：
- 从 feeds.json 读取订阅源配置（支持独立刷新间隔 interval_minutes）
- 并发抓取各源，单源失败不影响其他源并保留上次成功的 XML
- 输出 state.json 与渲染好的聚合首页 index.html 到发布目录
- 通过 stdout 打印汇总，供 GitHub Actions 决策是否推送 gh-pages
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import shutil
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bilibili_collection import generate_collection_feed
from rss_mirror import fetch_mirror, fetch_rolling_archive

TZ_CN = timezone(timedelta(hours=8))


def parse_feed_summary(path: Path) -> tuple[int, str]:
    try:
        root = ET.parse(path).getroot()
        channel = root.find("channel")
        if channel is not None:
            items = channel.findall("item")
            latest = (items[0].findtext("title") or "").strip() if items else ""
            return len(items), latest
        # Atom fallback
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries = root.findall("a:entry", ns) or root.findall("entry")
        latest = ""
        if entries:
            t = entries[0].find("a:title", ns)
            latest = ((t.text if t is not None else entries[0].findtext("title")) or "").strip()
        return len(entries), latest
    except Exception:
        return 0, ""


def sha256_file(path: Path) -> str:
    if not path.exists():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sync_one(feed: dict, site_url: str, out_dir: Path, seed_dir: Path, prev_state: dict, force: bool) -> tuple[dict, bool, str]:
    fid = feed["id"]
    out_name = feed["output"]
    out_path = out_dir / out_name
    seed_path = seed_dir / out_name
    interval_min = int(feed.get("interval_minutes", 15))
    now_ts = int(datetime.now(timezone.utc).timestamp())

    # 如果发布目录还没有该 XML，先用仓库里的种子文件兜底
    if not out_path.exists() and seed_path.exists():
        shutil.copy2(seed_path, out_path)

    prev = dict(prev_state.get(fid) or {})
    last_checked_ts = int(prev.get("last_checked_ts") or 0)
    before_hash = sha256_file(out_path)

    if not force and out_path.exists() and last_checked_ts and (now_ts - last_checked_ts) < interval_min * 60 - 60:
        count, latest = parse_feed_summary(out_path)
        prev.setdefault("status", "ok")
        prev["item_count"] = count
        prev["latest_title"] = latest
        prev["last_run_result"] = "skip"
        return prev, False, f"[SKIP] {fid} (未到 {interval_min} 分钟刷新间隔)"

    feed_url = site_url.rstrip("/") + "/" + out_name
    now_str = datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")

    try:
        ftype = feed["type"]
        if ftype == "mirror":
            max_items = feed.get("max_items")
            if max_items:
                fetch_rolling_archive(feed["url"], str(out_path), max_items=int(max_items))
            else:
                fetch_mirror(feed["url"], str(out_path))
        elif ftype == "bilibili_collection":
            generate_collection_feed(int(feed["uid"]), int(feed["sid"]), feed_url, str(out_path))
        else:
            raise ValueError(f"未知的源类型: {ftype}")

        after_hash = sha256_file(out_path)
        changed = after_hash != before_hash
        count, latest = parse_feed_summary(out_path)
        state = {
            "id": fid,
            "name": feed["name"],
            "output": out_name,
            "url": feed_url,
            "description": feed.get("description", ""),
            "interval_minutes": interval_min,
            "status": "ok",
            "item_count": count,
            "latest_title": latest,
            "last_checked_ts": now_ts,
            "last_success_at": now_str,
            "last_error": "",
            "last_run_result": "updated" if changed else "unchanged",
        }
        tag = "UPDATED" if changed else "OK"
        return state, changed, f"[{tag}] {fid}: {count} 条"
    except Exception as exc:
        count, latest = parse_feed_summary(out_path) if out_path.exists() else (0, "")
        state = {
            "id": fid,
            "name": feed["name"],
            "output": out_name,
            "url": feed_url,
            "description": feed.get("description", ""),
            "interval_minutes": interval_min,
            "status": "error",
            "item_count": count,
            "latest_title": latest,
            "last_checked_ts": now_ts,
            "last_success_at": prev.get("last_success_at", ""),
            "last_error": str(exc)[:240],
            "last_run_result": "error",
        }
        return state, False, f"[FAIL] {fid}: {exc}"


def render_index(template_path: Path, site_title: str, feeds: list[dict], states: dict, updated_at: str) -> str:
    cards: list[str] = []
    for feed in feeds:
        fid = feed["id"]
        st = states.get(fid) or {}
        url = html.escape(st.get("url") or f"./{feed['output']}")
        name = html.escape(feed["name"])
        desc = html.escape(feed.get("description") or "")
        status = st.get("status", "pending")
        badge_cls = "ok" if status == "ok" else ("err" if status == "error" else "pending")
        badge_txt = "正常" if status == "ok" else ("异常（保留旧版）" if status == "error" else "待同步")
        count = st.get("item_count", 0)
        latest = html.escape(st.get("latest_title") or "—")
        last_ok = html.escape(st.get("last_success_at") or "—")
        interval = int(feed.get("interval_minutes", 15))
        err_html = ""
        if st.get("last_error"):
            err_html = f'<div class="err-msg">最近错误：{html.escape(st["last_error"])}</div>'

        cards.append(
            f"""
    <section class="card">
      <div class="card-head">
        <div>
          <h2>{name}</h2>
          <p class="desc">{desc}</p>
        </div>
        <span class="badge {badge_cls}">{badge_txt}</span>
      </div>
      <div class="url-row">
        <code id="url-{html.escape(fid)}">{url}</code>
        <button class="copy-btn" data-target="url-{html.escape(fid)}">复制订阅地址</button>
      </div>
      <div class="meta">
        <span>条目：<strong>{count}</strong></span>
        <span>频率：每 <strong>{interval}</strong> 分钟</span>
        <span>最近成功：<strong>{last_ok}</strong> (UTC+8)</span>
      </div>
      <div class="latest">最新：{latest}</div>
      {err_html}
    </section>"""
        )

    tpl = template_path.read_text(encoding="utf-8")
    return (
        tpl.replace("__SITE_TITLE__", html.escape(site_title))
        .replace("__UPDATED_AT__", html.escape(updated_at))
        .replace("__FEED_CARDS__", "\n".join(cards))
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="feeds.json")
    parser.add_argument("--out", default="public")
    parser.add_argument("--seed", default="feeds")
    parser.add_argument("--template", default="site/index.html")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    site_title = cfg.get("site_title", "RSS Feeds")
    site_url = cfg["site_url"]
    feeds = cfg["feeds"]

    out_dir = Path(args.out)
    seed_dir = Path(args.seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / ".nojekyll").touch()

    state_path = out_dir / "state.json"
    prev_state: dict = {}
    if state_path.exists():
        try:
            prev_state = json.loads(state_path.read_text(encoding="utf-8")).get("feeds") or {}
        except Exception:
            prev_state = {}

    new_states: dict = {}
    any_xml_changed = False
    any_failed = False
    any_ran = False
    logs: list[str] = []

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {
            pool.submit(sync_one, f, site_url, out_dir, seed_dir, prev_state, args.force): f
            for f in feeds
        }
        for fut in as_completed(futs):
            feed = futs[fut]
            st, changed, msg = fut.result()
            new_states[feed["id"]] = st
            logs.append(msg)
            if changed:
                any_xml_changed = True
            if st.get("last_run_result") != "skip":
                any_ran = True
            if st.get("status") == "error":
                any_failed = True

    for line in sorted(logs):
        print(line)

    now_str = datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    # 只要有任意源执行了抓取（成功或失败）或首次部署，就更新 state.json 与 index.html
    state_obj = {"updated_at": now_str, "feeds": new_states}
    should_deploy = any_xml_changed or any_ran or not (out_dir / "index.html").exists()

    if should_deploy:
        state_path.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")
        index_html = render_index(Path(args.template), site_title, feeds, new_states, now_str)
        (out_dir / "index.html").write_text(index_html, encoding="utf-8")

    # 供 GitHub Actions 读取
    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        with open(gh_output, "a", encoding="utf-8") as f:
            f.write(f"deploy={'true' if should_deploy else 'false'}\n")
            f.write(f"any_xml_changed={'true' if any_xml_changed else 'false'}\n")
            f.write(f"any_failed={'true' if any_failed else 'false'}\n")

    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
