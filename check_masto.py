#!/usr/bin/env python3
import json, os, re, urllib.request

token = os.environ["MASTODON_TOKEN"]
inst = os.environ["MASTODON_INSTANCE"]

# Fetch ALL existing statuses (paginated)
all_posts = []
url = f"{inst}/api/v1/accounts/116207352341741573/statuses?limit=40&exclude_replies=false&exclude_reblogs=true"
while url:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req) as r:
        page = json.loads(r.read())
        link = r.headers.get("Link", "")
    if not page:
        break
    all_posts.extend(page)
    # Parse next link
    m = re.search(r'<([^>]+)>;\s*rel="next"', link)
    url = m.group(1) if m else None

print(f"Total existing statuses on @townos: {len(all_posts)}")
print()
print("Oldest 5:")
for p in all_posts[-5:]:
    text = re.sub(r"<[^>]+>", " ", p["content"])
    text = re.sub(r"\s+", " ", text).strip()[:120]
    print(f"  {p['created_at'][:10]}  {text}")
print()
print("Newest 5:")
for p in all_posts[:5]:
    text = re.sub(r"<[^>]+>", " ", p["content"])
    text = re.sub(r"\s+", " ", text).strip()[:120]
    print(f"  {p['created_at'][:10]}  {text}")

# Save for dedup checking
with open("/home/erikh/bsky-to-masto/masto_existing.json", "w") as f:
    json.dump(all_posts, f, indent=2)
