#!/usr/bin/env python3
"""Fetches the presigned URLs in the bodies that `live/cross_region.ei urls` prints (on stdin), each as it is and
with one digit of its signature changed. A good URL's answer is that the snapshot doesn't exist; the changed one is
refused. Prints the error codes only.

    eider run live/cross_region.ei -- urls | python3 -I scripts/copy-urls.py
"""
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


def code(url):
    if not re.match(r"https://(ec2|rds)\.[a-z0-9-]+\.amazonaws\.com/\?", url):
        return "not an AWS URL"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return "HTTP %d" % r.status
    except urllib.error.HTTPError as e:
        m = re.search(rb"<Code>([^<]*)</Code>", e.read())
        return "%s (HTTP %d)" % (m.group(1).decode() if m else "?", e.code)


for line in sys.stdin:
    if not line.startswith("BODY "):
        continue
    f = dict(urllib.parse.parse_qsl(line[5:].strip()))
    url = f.get("PresignedUrl") or f.get("PreSignedUrl")
    if not url:
        print(f["Action"], "no URL")
        continue
    last = "0" if url[-1] != "0" else "1"
    print(f["Action"], "| as made:", code(url), "| changed:", code(url[:-1] + last))
