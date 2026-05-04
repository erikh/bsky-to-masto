#!/usr/bin/env python3
"""Fetch all post records authored by a Bluesky account.

Uses com.atproto.repo.listRecords on app.bsky.feed.post, which returns ONLY
records the user authored (no reposts of others). Reposts live in a separate
collection (app.bsky.feed.repost) and are not included.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

DID = os.environ["BSKY_DID"]
PDS = "https://bsky.social"
ENDPOINT = f"{PDS}/xrpc/com.atproto.repo.listRecords"

def fetch_page(cursor=None, limit=100):
    params = {"repo": DID, "collection": "app.bsky.feed.post", "limit": str(limit)}
    if cursor:
        params["cursor"] = cursor
    url = ENDPOINT + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())

records = []
cursor = None
while True:
    page = fetch_page(cursor)
    records.extend(page.get("records", []))
    cursor = page.get("cursor")
    print(f"  fetched {len(records)} so far...", file=sys.stderr)
    if not cursor or not page.get("records"):
        break
    time.sleep(0.2)

# Sort oldest-first by record createdAt
def created_at(rec):
    return rec.get("value", {}).get("createdAt", "")

records.sort(key=created_at)

with open("/home/erikh/bsky-to-masto/posts.json", "w") as f:
    json.dump(records, f, indent=2)

# Stats
total = len(records)
replies_to_others = 0
self_replies = 0
top_level = 0
with_images = 0
with_video = 0
quote_posts = 0
external_link = 0

for rec in records:
    v = rec["value"]
    reply = v.get("reply")
    if reply:
        parent_uri = reply.get("parent", {}).get("uri", "")
        if f"/{DID}/" in parent_uri:
            self_replies += 1
        else:
            replies_to_others += 1
    else:
        top_level += 1
    embed = v.get("embed") or {}
    et = embed.get("$type", "")
    if et == "app.bsky.embed.images":
        with_images += 1
    elif et == "app.bsky.embed.video":
        with_video += 1
    elif et == "app.bsky.embed.record":
        quote_posts += 1
    elif et == "app.bsky.embed.recordWithMedia":
        quote_posts += 1
        media = embed.get("media", {})
        if media.get("$type") == "app.bsky.embed.images":
            with_images += 1
        elif media.get("$type") == "app.bsky.embed.video":
            with_video += 1
    elif et == "app.bsky.embed.external":
        external_link += 1

print()
print(f"Total authored posts: {total}")
print(f"  Top-level (no reply):  {top_level}")
print(f"  Self-replies (thread): {self_replies}")
print(f"  Replies to others:     {replies_to_others}")
print(f"With images:    {with_images}")
print(f"With video:     {with_video}")
print(f"Quote posts:    {quote_posts}")
print(f"External link:  {external_link}")
print()
print(f"Date range: {created_at(records[0])} -> {created_at(records[-1])}")
