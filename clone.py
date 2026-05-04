#!/usr/bin/env python3
"""Clone Bluesky posts to Mastodon (@townos@mastodon.social).

Defaults to --dry-run. Pass --post to actually publish.
State (which rkeys have been posted) is persisted in state.json so re-runs resume.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from urllib.error import HTTPError

DID = os.environ["BSKY_DID"]
HANDLE = os.environ["BSKY_HANDLE"]
TOKEN = os.environ["MASTODON_TOKEN"]
INSTANCE = os.environ["MASTODON_INSTANCE"]
MAX_CHARS = 500
DATA_DIR = "/home/erikh/bsky-to-masto"
STATE_FILE = f"{DATA_DIR}/state.json"
POSTS_FILE = f"{DATA_DIR}/posts.json"

_handle_cache = {}
def did_to_handle(did):
    if did in _handle_cache:
        return _handle_cache[did]
    h = did
    try:
        url = f"https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile?actor={did}"
        with urllib.request.urlopen(url, timeout=15) as r:
            h = json.loads(r.read()).get("handle", did) or did
    except Exception:
        pass
    _handle_cache[did] = h
    return h

def at_uri_to_url(at_uri):
    m = re.match(r"at://([^/]+)/app\.bsky\.feed\.post/([^/]+)", at_uri)
    if not m:
        return at_uri
    did, rkey = m.group(1), m.group(2)
    return f"https://bsky.app/profile/{did_to_handle(did)}/post/{rkey}"

def rkey_of(record):
    return record["uri"].rsplit("/", 1)[-1]

def bsky_post_url(rkey):
    return f"https://bsky.app/profile/{HANDLE}/post/{rkey}"

def is_reply_to_others(rec):
    reply = rec["value"].get("reply")
    if not reply:
        return False
    return f"/{DID}/" not in reply.get("parent", {}).get("uri", "")

def get_image_blobs(rec):
    embed = rec["value"].get("embed") or {}
    et = embed.get("$type")
    src = None
    if et == "app.bsky.embed.images":
        src = embed
    elif et == "app.bsky.embed.recordWithMedia":
        m = embed.get("media") or {}
        if m.get("$type") == "app.bsky.embed.images":
            src = m
    if not src:
        return
    for img in src.get("images", []):
        cid = img.get("image", {}).get("ref", {}).get("$link")
        if not cid:
            continue
        yield cid, img.get("alt", ""), img.get("image", {}).get("mimeType", "image/jpeg")

def fetch_image(cid, max_retries=4):
    url = f"https://cdn.bsky.app/img/feed_fullsize/plain/{DID}/{cid}@jpeg"
    for attempt in range(1, max_retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "bsky-to-masto/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt == max_retries:
                raise
            wait = min(2 ** attempt, 30)
            sys.stderr.write(f"  bsky CDN err {cid}: {e} -> sleep {wait}s (attempt {attempt})\n")
            time.sleep(wait)

def _build_request(method, path, json_data, files):
    url = INSTANCE + path
    h = {"Authorization": f"Bearer {TOKEN}", "User-Agent": "bsky-to-masto/1.0"}
    body = None
    if files:
        boundary = "----masto" + str(int(time.time() * 1000))
        parts = []
        for k, v in files.items():
            if isinstance(v, tuple):
                fname, fbytes, ctype = v
                parts.append(
                    (f"--{boundary}\r\n"
                     f'Content-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                     f"Content-Type: {ctype}\r\n\r\n").encode() + fbytes + b"\r\n"
                )
            else:
                parts.append(
                    (f"--{boundary}\r\n"
                     f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                     f"{v}\r\n").encode()
                )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        h["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif json_data is not None:
        body = json.dumps(json_data).encode()
        h["Content-Type"] = "application/json"
    return urllib.request.Request(url, data=body, headers=h, method=method)

def _seconds_until_reset(headers):
    """Parse X-RateLimit-Reset (ISO8601) -> seconds until reset; fallback to Retry-After."""
    reset = headers.get("X-RateLimit-Reset") if headers else None
    if reset:
        try:
            from datetime import datetime, timezone
            dt = datetime.fromisoformat(reset.replace("Z", "+00:00"))
            return max(0, int(dt.timestamp() - time.time())) + 5
        except Exception:
            pass
    ra = headers.get("Retry-After") if headers else None
    if ra:
        try:
            return int(ra) + 5
        except Exception:
            pass
    return 60

def masto_request(method, path, json_data=None, files=None, max_retries=6):
    attempt = 0
    while True:
        attempt += 1
        req = _build_request(method, path, json_data, files)
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
                return r.status, json.loads(data) if data else {}
        except HTTPError as e:
            err_body = e.read().decode("utf-8", "replace")
            if e.code == 429 and attempt <= max_retries:
                wait = _seconds_until_reset(e.headers)
                wait = min(wait, 1800)
                sys.stderr.write(f"  HTTP 429 {method} {path} -> sleeping {wait}s (attempt {attempt})\n")
                time.sleep(wait)
                continue
            if e.code in (500, 502, 503, 504) and attempt <= max_retries:
                wait = min(2 ** attempt, 60)
                sys.stderr.write(f"  HTTP {e.code} {method} {path} -> sleeping {wait}s (attempt {attempt})\n")
                time.sleep(wait)
                continue
            sys.stderr.write(f"  HTTP {e.code} {method} {path}: {err_body[:300]}\n")
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt <= max_retries:
                wait = min(2 ** attempt, 60)
                sys.stderr.write(f"  Network err {method} {path}: {e} -> sleeping {wait}s (attempt {attempt})\n")
                time.sleep(wait)
                continue
            raise

def upload_media(filename, image_bytes, alt):
    status, m = masto_request("POST", "/api/v2/media", files={
        "file": (filename, image_bytes, "image/jpeg"),
        "description": (alt or "")[:1500],
    })
    return status, m

def wait_media_ready(media_id, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            _, res = masto_request("GET", f"/api/v1/media/{media_id}")
            if res.get("url"):
                return res
        except HTTPError as e:
            if e.code not in (206, 404):
                raise
        time.sleep(3)
    return None

def post_status(text, media_ids=None):
    data = {"status": text, "visibility": "public"}
    if media_ids:
        data["media_ids"] = media_ids
    _, res = masto_request("POST", "/api/v1/statuses", json_data=data)
    return res

def expand_facets(text, facets):
    """Replace facet-linked spans with their full URI (Bluesky display-truncates URLs)."""
    if not facets:
        return text
    text_bytes = text.encode("utf-8")
    by_start = sorted(
        facets,
        key=lambda f: f.get("index", {}).get("byteStart", 0),
        reverse=True,
    )
    for f in by_start:
        link = next(
            (feat for feat in f.get("features", [])
             if feat.get("$type") == "app.bsky.richtext.facet#link"),
            None,
        )
        if not link:
            continue
        idx = f.get("index", {})
        bs, be = idx.get("byteStart"), idx.get("byteEnd")
        if bs is None or be is None:
            continue
        text_bytes = text_bytes[:bs] + link["uri"].encode("utf-8") + text_bytes[be:]
    return text_bytes.decode("utf-8", errors="replace")

def _norm_url(u):
    return (u or "").rstrip("/").lower()

def build_text(rec):
    v = rec["value"]
    text = expand_facets(v.get("text") or "", v.get("facets") or []).strip()
    embed = v.get("embed") or {}
    et = embed.get("$type")
    # External-link embeds: append URL if it's not already mentioned
    external_uri = None
    if et == "app.bsky.embed.external":
        external_uri = embed.get("external", {}).get("uri")
    elif et == "app.bsky.embed.recordWithMedia":
        m = embed.get("media") or {}
        if m.get("$type") == "app.bsky.embed.external":
            external_uri = m.get("external", {}).get("uri")
    if external_uri and _norm_url(external_uri) not in _norm_url(text):
        text = (text + ("\n\n" if text else "") + external_uri).strip()
    # Quote post: append URL of quoted record
    quoted_uri = None
    if et == "app.bsky.embed.record":
        quoted_uri = embed.get("record", {}).get("uri")
    elif et == "app.bsky.embed.recordWithMedia":
        quoted_uri = embed.get("record", {}).get("record", {}).get("uri")
    if quoted_uri:
        url = at_uri_to_url(quoted_uri)
        text = (text + ("\n\n" if text else "") + url).strip()
    return text

def truncate_with_link(text, link, limit=MAX_CHARS):
    if len(text) <= limit:
        return text
    suffix = f"… {link}"
    keep = limit - len(suffix) - 1
    if keep < 0:
        return link[:limit]
    cut = text[:keep]
    sp = cut.rfind(" ")
    if sp > keep * 0.7:
        cut = cut[:sp]
    return cut.rstrip() + suffix

def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="default: only print plan")
    g.add_argument("--post", action="store_true", help="actually publish to Mastodon")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=2.5, help="seconds between posts")
    args = ap.parse_args()
    do_post = args.post

    state = {"posted_rkeys": []}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            state = json.load(f)
    posted = set(state["posted_rkeys"])

    with open(POSTS_FILE) as f:
        records = json.load(f)

    eligible = [r for r in records if not is_reply_to_others(r)]
    todo = [r for r in eligible if rkey_of(r) not in posted]

    print(f"Total Bluesky records:   {len(records)}")
    print(f"Eligible (excl. replies-to-others): {len(eligible)}")
    print(f"Already posted (state):  {len(eligible) - len(todo)}")
    print(f"To process this run:     {len(todo)}")
    if args.limit and args.limit < len(todo):
        todo = todo[:args.limit]
        print(f"  (limited to {len(todo)})")
    print(f"Mode: {'POST' if do_post else 'DRY-RUN'}")
    print()

    success = 0
    failures = []
    for i, rec in enumerate(todo, 1):
        rkey = rkey_of(rec)
        v = rec["value"]
        ts = v.get("createdAt", "")
        text = build_text(rec)
        text = truncate_with_link(text, bsky_post_url(rkey))
        images = list(get_image_blobs(rec))
        n_imgs = len(images)
        print(f"[{i}/{len(todo)}] {ts}  rkey={rkey}  imgs={n_imgs}  chars={len(text)}")
        snippet = (text.replace("\n", " ⏎ ") or "<empty>")
        print(f"     {snippet[:200]}{'…' if len(snippet) > 200 else ''}")
        if n_imgs > 4:
            print(f"     (Mastodon caps at 4 imgs; will post first 4)")
        if not do_post:
            continue
        try:
            media_ids = []
            for cid, alt, _mime in images[:4]:
                img_bytes = fetch_image(cid)
                status, m = upload_media(f"{cid}.jpg", img_bytes, alt)
                mid = m["id"]
                if status != 200 or not m.get("url"):
                    waited = wait_media_ready(mid)
                    if not waited:
                        sys.stderr.write(f"  warn: media {mid} not ready in time, attaching anyway\n")
                media_ids.append(mid)
            res = post_status(text, media_ids=media_ids if media_ids else None)
            print(f"     -> {res.get('url', '<no url>')}")
            posted.add(rkey)
            state["posted_rkeys"] = sorted(posted)
            with open(STATE_FILE, "w") as f:
                json.dump(state, f, indent=2)
            success += 1
        except Exception as e:
            sys.stderr.write(f"  ERROR posting {rkey}: {e}\n")
            failures.append((rkey, str(e)))
        if i < len(todo):
            time.sleep(args.delay)

    print()
    print(f"Done. success={success}  failures={len(failures)}")
    for rkey, err in failures[:20]:
        print(f"  FAIL {rkey}: {err}")

if __name__ == "__main__":
    main()
