#!/usr/bin/env python3
"""Actioner telegram skill: read PUBLIC Telegram channels as feed items (JSON lines).

Reads the `type: telegram` entries of feeds.yaml (each with a `channel`) from the
channel's t.me/s/<channel> web preview: no login, latest ~20 posts. Private channels
are not supported. Other entry types are ignored; the ingest skill fetches those.

One-off use without feeds.yaml:  fetch.py --channel <name> [--since YYYY-MM-DD]

Output (stdout): one JSON object per item:
  {"source", "title", "url", "snippet", "published", "type"}
Then a final line: {"_coverage": [{"name", "type", "ok", "items", "error"}]}
Errors never abort the run: a failing source is reported in _coverage with ok=false.

Usage: fetch_sources.py [feeds.yaml] [--since YYYY-MM-DD]   (default since: 2 days ago, UTC)
Standard library plus PyYAML only.
"""
import datetime as dt
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

UA = "Mozilla/5.0 (compatible; actioner-telegram)"
TIMEOUT = 30


def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


MSG_RE = re.compile(r'<div class="tgme_widget_message [^"]*"[^>]*data-post="([^"]+)"(.*?)(?=<div class="tgme_widget_message [^"]*"[^>]*data-post=|\Z)', re.S)
# js-message_text is the post itself; js-message_reply_text is the quoted post it replies to.
TEXT_RE = re.compile(r'<div class="tgme_widget_message_text[^"]*\bjs-message_text\b[^"]*"[^>]*>(.*?)</div>', re.S)
TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"')
LINK_RE = re.compile(r'<a[^>]*href="(https?://[^"]+)"')


def strip_tags(s):
    s = re.sub(r"<br\s*/?>", "\n", s)
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def telegram(entry, since):
    """Recent posts from a public channel's web preview (no login, ~20 latest posts)."""
    channel = entry["channel"].lstrip("@")
    page = get(f"https://t.me/s/{urllib.parse.quote(channel)}")
    if "tgme_widget_message" not in page:
        raise RuntimeError("no public posts found (channel private, renamed, or preview disabled)")
    items = []
    for post, body in MSG_RE.findall(page):
        when = TIME_RE.search(body)
        published = when.group(1) if when else None
        if published and published[:10] < since.isoformat():
            continue
        m = TEXT_RE.search(body)
        text = strip_tags(m.group(1)) if m else ""
        if not text:
            continue  # media-only post
        links = [u for u in LINK_RE.findall(m.group(1)) if "t.me/" not in u] if m else []
        items.append({
            "title": text.splitlines()[0][:160],
            "url": links[0] if links else f"https://t.me/{post}",
            "snippet": text[:1000] + (f"\nPost: https://t.me/{post}" if links else ""),
            "published": published,
        })
    return items


HANDLERS = {"telegram": telegram}


def main(argv):
    path, since = "feeds.yaml", dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=2)
    channels = []
    args = iter(argv)
    for a in args:
        if a == "--since":
            since = dt.date.fromisoformat(next(args))
        elif a == "--channel":
            channels.append(next(args))
        else:
            path = a
    if channels:
        entries = [{"name": c, "type": "telegram", "channel": c} for c in channels]
    else:
        cfg = yaml.safe_load(open(path)) or {}
        entries = (cfg.get("feeds") or []) + (cfg.get("custom_feeds") or [])
    coverage = []
    for e in entries:
        kind = e.get("type", "url")
        if kind not in HANDLERS:
            continue
        name = e.get("name", kind)
        try:
            got = HANDLERS[kind](e, since)
            for it in got:
                print(json.dumps({"source": name, "type": kind, **it}, ensure_ascii=False))
            coverage.append({"name": name, "type": kind, "ok": True, "items": len(got), "error": None})
        except Exception as ex:  # one bad source never blocks the run
            coverage.append({"name": name, "type": kind, "ok": False, "items": 0, "error": f"{type(ex).__name__}: {ex}"})
            print(f"[WARN] Failed to fetch: {name} ({kind}) — {ex}", file=sys.stderr)
    print(json.dumps({"_coverage": coverage}))


if __name__ == "__main__":
    main(sys.argv[1:])
