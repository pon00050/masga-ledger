#!/usr/bin/env python3
"""Recompute every number this site publishes. Standard library only (Python 3.8+). Exit 1 on any difference.

    python3 code/verify_public.py          # offline: file fingerprints, and every count in data/headline.csv from data/ledger.csv
    python3 code/verify_public.py --fetch  # also re-download each source URL and check that each quote still appears
                                           # (a page that has changed or blocks scripts is reported, not failed:
                                           #  news sites edit and paywall pages; the saved fingerprint is the record)
"""
import csv, hashlib, html, pathlib, re, sys, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
FAILS = []


def rows(name):
    with open(DATA / name, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def norm(s):
    s = s.replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'").replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", "", s).lower()


sums = ROOT / "SHA256SUMS.txt"
if sums.exists():
    for line in sums.read_text(encoding="utf-8").splitlines():
        h, rel = line.split("  ", 1)
        p = ROOT / rel
        if not p.exists() or hashlib.sha256(p.read_bytes()).hexdigest() != h:
            FAILS.append(f"fingerprint: {rel}")

led = rows("ledger.csv")
want = {r["metric"]: int(r["value"]) for r in rows("headline.csv")}
got = {
    "ledger_rows": len({r["row"] for r in led}),
    "cells": len(led),
    "cells_proven": sum(r["state"] == "proven" for r in led),
    "cells_denied_or_delayed": sum(r["state"] == "denied_or_delayed" for r in led),
    "cells_not_found": sum(r["state"] == "not_found" for r in led),
    "sources": len(rows("sources.csv")),
    "korean_fund_shipbuilding_projects_selected": int(any(r["row"] == "L02" and r["rung"] == "4" and r["state"] == "proven" for r in led)),
}
for k, v in want.items():
    if got.get(k) != v:
        FAILS.append(f"headline {k}: published {v}, recomputed {got.get(k)}")
for r in led:
    if r["state"] in ("proven", "denied_or_delayed") and not (r["quote"] and r["url"] and len(r["snapshot_sha256"]) == 64):
        FAILS.append(f"{r['row']} rung {r['rung']}: quoted cell lacks quote, URL or snapshot fingerprint")

if "--fetch" in sys.argv:
    seen = {}
    for r in led + rows("context.csv"):
        if not r.get("url") or not r.get("quote"):
            continue
        if r["url"] not in seen:
            try:
                req = urllib.request.Request(r["url"], headers={"User-Agent": "Mozilla/5.0 (verify_public.py; masga-ledger)"})
                raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
                seen[r["url"]] = norm(html.unescape(re.sub(r"<[^>]+>", " ", raw)))
            except Exception as e:
                seen[r["url"]] = None
                print(f"REPORT {r['url']}: not fetched ({type(e).__name__}); use the saved fingerprint")
        t = seen[r["url"]]
        if t is not None:
            print(("ok     " if norm(r["quote"]) in t else "REPORT ") + f"{r.get('row', r.get('id'))}: quote {'found' if norm(r['quote']) in t else 'not found on the live page'}")

print("PASS" if not FAILS else "FAIL")
for f in FAILS:
    print("  -", f)
sys.exit(1 if FAILS else 0)
