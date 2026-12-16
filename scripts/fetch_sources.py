#!/usr/bin/env python3
"""Fetch Actioner's non-RSS feed types and print normalized items as JSON lines.

Handles the entries in feeds.yaml whose `type` is one of:
  vulncheck_kev  VulnCheck KEV (known exploited vulns). Needs a free VulnCheck
                 Community token, injected by the environment as a network secret
                 for api.vulncheck.com, or set in VULNCHECK_API_TOKEN.
  telegram       A PUBLIC Telegram channel, read from its t.me/s/<channel> preview.

`url` and `repo` entries are ignored here; the ingest skill fetches those itself.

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
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

UA = "Mozilla/5.0 (compatible; actioner-ingest)"
TIMEOUT = 30


def get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def vulncheck_kev(entry, since):
    """Entries added to VulnCheck KEV on or after `since`."""
    base = "https://api.vulncheck.com/v3/index/vulncheck-kev"
    headers = {"Accept": "application/json"}
    token = os.environ.get("VULNCHECK_API_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # _timestamp (last modified) >= since is a superset of date_added >= since.
    params = {"lastModStartDate": since.isoformat(), "limit": 100, "start_cursor": ""}
    items, pages = [], 0
    while pages < int(entry.get("max_pages", 20)):
        url = base + "?" + urllib.parse.urlencode(params)
        try:
            data = json.loads(get(url, headers))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise RuntimeError(
                    f"HTTP {e.code}: no VulnCheck token reached the API. Save a free "
                    "Community token as a network secret for api.vulncheck.com "
                    "(or set VULNCHECK_API_TOKEN)") from None
            raise
        pages += 1
        for k in data.get("data") or []:
            added = (k.get("date_added") or "")[:10]
            if added and added < since.isoformat():
                continue  # modified recently, but not newly added
            cves = ", ".join(k.get("cve") or [])
            refs = [r.get("url") for r in (k.get("vulncheck_reported_exploitation") or []) if r.get("url")]
            name = k.get("vulnerabilityName") or f"{k.get('vendorProject', '')} {k.get('product', '')}".strip()
            items.append({
                "title": f"{cves}: {name}".strip(": "),
                "url": refs[0] if refs else f"https://vulncheck.com/browse/cve/{(k.get('cve') or [''])[0]}",
                "snippet": " ".join(filter(None, [
                    k.get("shortDescription"),
                    f"Ransomware use: {k['knownRansomwareCampaignUse']}." if k.get("knownRansomwareCampaignUse") else "",
                    f"Exploitation reports: {len(refs)}." if refs else "",
                    f"Public exploits (XDB): {len(k.get('vulncheck_xdb') or [])}." if k.get("vulncheck_xdb") else "",
                    f"CISA KEV since {k['cisa_date_added'][:10]}." if k.get("cisa_date_added") else "Not in CISA KEV.",
                ])),
                "published": k.get("date_added"),
            })
        nxt = (data.get("_meta") or {}).get("next_cursor")
        if not nxt:
            break
        params = {"cursor": nxt, "limit": 100}
    return items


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


HANDLERS = {"vulncheck_kev": vulncheck_kev, "telegram": telegram}


def main(argv):
    path, since = "feeds.yaml", dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=2)
    args = iter(argv)
    for a in args:
        if a == "--since":
            since = dt.date.fromisoformat(next(args))
        else:
            path = a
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
