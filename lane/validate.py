"""validate.py: classify a proposed site change as AUTO, GATED or REJECT. Deterministic; no model involved.

Lives in the PUBLIC repo (lane/), next to allowlist.json and render.py. The auto-publish workflow runs it from the public
repo's own protected main (the workflow's own commit), never from the desk repo or the proposal, so a routine cannot
loosen it. Standard library only.

  python -I -B -X utf8 lane/validate.py files CHANGED_PATHS_FILE
  python -I -B -X utf8 lane/validate.py data OLD_STATE NEW_STATE LIVE_SOURCES_CSV [--split OUT_STATE] [--today YYYY-MM-DD]
  python -I -B -X utf8 lane/validate.py tree OLD_PUBLIC_DIR NEW_PUBLIC_DIR NEW_STATE
  python -I -B -X utf8 lane/validate.py all CHANGED_PATHS_FILE OLD_STATE NEW_STATE LIVE_SOURCES_CSV OLD_PUBLIC NEW_PUBLIC [--split OUT]

Prints one JSON line {"verdict", "reasons", ...}. Exit code 0 = AUTO, 10 = GATED, 20 = REJECT.
  REJECT: an allowlisted field holds an invalid value (bad date, unknown enum, over-long or linked title, unpublished source).
  GATED:  anything outside the allowlist (any other file, any other field, row/request added or removed, watch item edited).
  AUTO:   every change is allowlisted and valid, and the built site differs only inside the regions those fields render into.
With --split, a mixed proposal writes OUT_STATE = old state plus only the valid allowlisted changes (the AUTO part).
"""
import csv, datetime, fnmatch, hashlib, json, pathlib, re, sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import render  # noqa: E402  (the pinned copy next to this file)

AL = json.loads((HERE / "allowlist.json").read_text(encoding="utf-8"))
LO, HI = AL["date_range"]
ENUMS = {f["path"].split(".")[-1]: f["values"] for f in AL["fields"] if f["type"] == "enum"}
REQ_DATES = {f["path"].split(".")[-1] for f in AL["fields"] if f["path"].startswith("requests") and f["type"] == "date|null"}
REQ_FIELDS = REQ_DATES | set(ENUMS)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LINKY = re.compile(r"(?i)https?://|www\.|<|>|\[|\]\(|\]|\(|\)|\{|\}|`")


def ok_date(v, today, not_future=False, nullable=False):
    if v is None:
        return nullable
    if not isinstance(v, str) or not DATE.match(v):
        return False
    try:
        d = datetime.date.fromisoformat(v)
    except ValueError:
        return False
    if not (LO <= v <= HI):
        return False
    return not (not_future and d > today + datetime.timedelta(days=1))


def ok_plain(v, n):
    return isinstance(v, str) and 0 < len(v) <= n and not LINKY.search(v) and not any(ord(c) < 32 for c in v) and v == v.strip()


def live_sources(path):
    return {r["id"] for r in csv.DictReader(open(path, encoding="utf-8")) if r.get("snapshot_file") and r.get("snapshot_sha256")}


def check_files(changed):
    other = [p for p in changed if p and p != AL["data_file"]]
    return ("GATED", [f"file outside the allowlist changed: {p}" for p in other]) if other else ("AUTO", [])


def check_data(old, new, sources, today):
    """Return (verdict, reasons, auto_state)."""
    reasons, gated, reject = [], False, False
    auto = json.loads(json.dumps(old))
    if set(new) != set(old):
        gated = True; reasons.append(f"top-level keys changed: {sorted(set(old) ^ set(new))}")
    for k in set(old) & set(new) - {"site", "rows", "requests", "watch"}:
        if old[k] != new[k]:
            gated = True; reasons.append(f"non-allowlisted key changed: {k}")
    # site
    so, sn = old.get("site", {}), new.get("site", {})
    if set(so) != set(sn) or any(so[k] != sn[k] for k in so if k != "last_checked"):
        gated = True; reasons.append("site: non-allowlisted field changed")
    if sn.get("last_checked") != so.get("last_checked"):
        if ok_date(sn.get("last_checked"), today, not_future=True):
            auto["site"]["last_checked"] = sn["last_checked"]
        else:
            reject = True; reasons.append(f"site.last_checked invalid: {sn.get('last_checked')!r}")
    # rows
    ro, rn = old.get("rows", {}), new.get("rows", {})
    if set(ro) != set(rn):
        gated = True; reasons.append(f"rows added/removed: {sorted(set(ro) ^ set(rn))}")
    for rid in set(ro) & set(rn):
        if set(ro[rid]) != set(rn[rid]) or any(ro[rid][f] != rn[rid][f] for f in ro[rid] if f != "last_checked"):
            gated = True; reasons.append(f"rows.{rid}: non-allowlisted field changed")
        if rn[rid].get("last_checked") != ro[rid].get("last_checked"):
            if ok_date(rn[rid].get("last_checked"), today, not_future=True):
                auto["rows"][rid]["last_checked"] = rn[rid]["last_checked"]
            else:
                reject = True; reasons.append(f"rows.{rid}.last_checked invalid: {rn[rid].get('last_checked')!r}")
    # requests (same ids, same order)
    qo, qn = old.get("requests", []), new.get("requests", [])
    if [q["id"] for q in qo] != [q["id"] for q in qn]:
        gated = True; reasons.append("requests added, removed or reordered")
    else:
        for i, (a, b) in enumerate(zip(qo, qn)):
            if set(a) != set(b):
                gated = True; reasons.append(f"requests[{a['id']}]: fields added/removed")
            for f in set(a) | set(b):
                if a.get(f) == b.get(f):
                    continue
                if f not in REQ_FIELDS:
                    gated = True; reasons.append(f"requests[{a['id']}].{f}: not allowlisted (free text or identity)")
                    continue
                good = (b.get(f) in ENUMS[f]) if f in ENUMS else ok_date(b.get(f), today, nullable=True)
                if good:
                    auto["requests"][i][f] = b.get(f)
                else:
                    reject = True; reasons.append(f"requests[{a['id']}].{f} invalid: {b.get(f)!r}")
    # watch (append-only)
    wo, wn = old.get("watch", []), new.get("watch", [])
    if wn[:len(wo)] != wo:
        gated = True; reasons.append("existing watch items edited, removed or reordered")
    else:
        ids = {x["id"] for x in wo}
        for x in wn[len(wo):]:
            spec = AL["append_only"]["item"]
            bad = []
            if set(x) != set(spec):
                bad.append(f"fields {sorted(set(x) ^ set(spec))}")
            if not (isinstance(x.get("id"), str) and SLUG.match(x["id"])) or x.get("id") in ids:
                bad.append("id")
            if not ok_date(x.get("date"), today):
                bad.append("date")
            if not ok_plain(x.get("title_en"), spec["title_en"]["max"]):
                bad.append("title_en (plain text, 1-120 chars, no links)")
            if not ok_plain(x.get("title_ko"), spec["title_ko"]["max"]):
                bad.append("title_ko (plain text, 1-120 chars, no links)")
            if x.get("source") not in sources:
                bad.append(f"source {x.get('source')!r} is not an already-published saved copy")
            if not ok_date(x.get("auto_added"), today, not_future=True):
                bad.append("auto_added")
            if bad:
                reject = True; reasons.append(f"watch item {x.get('id')!r} invalid: {', '.join(bad)}")
            else:
                auto["watch"].append(x); ids.add(x["id"])
    if reject:
        return "REJECT", reasons, auto
    return ("GATED" if gated else "AUTO"), reasons, auto


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def strip_regions(t):
    return re.sub(r"<!--auto:([\w.]+)-->.*?<!--/auto:\1-->", r"<!--auto:\1--><!--/auto:\1-->", t, flags=re.S)


def check_tree(old_dir, new_dir, state):
    old_dir, new_dir = pathlib.Path(old_dir), pathlib.Path(new_dir)
    reasons = []
    files = lambda d: {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file() and ".git" not in p.relative_to(d).parts}
    fo, fn = files(old_dir), files(new_dir)
    if fo != fn:
        reasons.append(f"files added/removed: {sorted(fo ^ fn)[:10]}")
    expect = render.regions(state)
    canon = render.canonical(state)
    for rel in sorted(fo & fn):
        a, b = (old_dir / rel).read_bytes(), (new_dir / rel).read_bytes()
        if rel in ("SHA256SUMS.txt", "docs/SHA256SUMS.txt"):
            base = new_dir if rel == "SHA256SUMS.txt" else new_dir / "docs"
            for line in b.decode("utf-8").splitlines():
                h, p = line.split("  ", 1)
                if not (base / p).is_file() or sha(base / p) != h:
                    reasons.append(f"{rel}: wrong fingerprint for {p}")
            continue
        if a == b:
            continue
        if rel in ("data/site_state.json", "docs/data/site_state.json"):
            if b.decode("utf-8") != canon:
                reasons.append(f"{rel} is not the canonical rendering of the validated state")
            continue
        if rel == "docs/sitemap.xml":
            ta, tb = a.decode("utf-8"), b.decode("utf-8")
            strip = lambda t: re.sub(r"<lastmod>[^<]*</lastmod>", "<lastmod></lastmod>", t)
            if strip(ta) != strip(tb):
                reasons.append("docs/sitemap.xml changed beyond lastmod")
                continue
            live_url = min(re.findall(r"<loc>([^<]*)</loc>", ta), key=len)   # the index page's loc
            old_lm, new_lm = render.old_lastmods(ta, live_url), render.old_lastmods(tb, live_url)
            for o, lm in new_lm.items():
                op, np_ = old_dir / "docs" / o, new_dir / "docs" / o
                want = render.sitemap_lastmod(o, op.read_text(encoding="utf-8") if op.is_file() else None,
                                              np_.read_text(encoding="utf-8"), old_lm.get(o), state)
                if lm != want:
                    reasons.append(f"docs/sitemap.xml: lastmod for {o} is {lm}, expected {want} (unchanged content keeps its date)")
            continue
        if fnmatch.fnmatch(rel, "docs/*.html"):
            ta, tb = a.decode("utf-8"), b.decode("utf-8")
            if strip_regions(ta) != strip_regions(tb):
                reasons.append(f"{rel}: changed outside auto regions")
            for m in re.finditer(r"<!--auto:([\w.]+)-->(.*?)<!--/auto:\1-->", tb, flags=re.S):
                if expect.get(m.group(1)) != m.group(2):
                    reasons.append(f"{rel}: region {m.group(1)} is not the deterministic rendering of the data")
            continue
        reasons.append(f"{rel}: changed (not an auto-lane file)")
    return ("AUTO" if not reasons else "GATED"), reasons


def emit(verdict, reasons, **kw):
    print(json.dumps({"verdict": verdict, "reasons": reasons, **kw}, ensure_ascii=False))
    sys.exit({"AUTO": 0, "GATED": 10, "REJECT": 20}[verdict])


def main():
    a = sys.argv[1:]
    today = datetime.date.fromisoformat(a[a.index("--today") + 1]) if "--today" in a else datetime.datetime.now(datetime.timezone.utc).date()
    split = a[a.index("--split") + 1] if "--split" in a else None
    mode = a[0]
    load = lambda p: json.loads(pathlib.Path(p).read_text(encoding="utf-8"))
    if mode == "files":
        v, r = check_files(pathlib.Path(a[1]).read_text(encoding="utf-8").split())
        emit(v, r)
    if mode == "data":
        v, r, auto = check_data(load(a[1]), load(a[2]), live_sources(a[3]), today)
        if split:
            pathlib.Path(split).write_text(render.canonical(auto), encoding="utf-8")
        emit(v, r, auto_part_differs_from_old=(auto != load(a[1])))
    if mode == "tree":
        v, r = check_tree(a[1], a[2], load(a[3]))
        emit(v, r)
    if mode == "all":
        changed, old, new, src, op, np_ = a[1], load(a[2]), load(a[3]), live_sources(a[4]), a[5], a[6]
        vf, rf = check_files(pathlib.Path(changed).read_text(encoding="utf-8").split())
        vd, rd, auto = check_data(old, new, src, today)
        if split:
            pathlib.Path(split).write_text(render.canonical(auto), encoding="utf-8")
        if vd == "REJECT":
            emit("REJECT", rf + rd)
        vt, rt = check_tree(op, np_, new) if vf == vd == "AUTO" else ("GATED", ["tree not checked: data or files already GATED"])
        verdict = "AUTO" if vf == vd == vt == "AUTO" else "GATED"
        emit(verdict, rf + rd + rt, auto_part_differs_from_old=(auto != old))
    sys.exit("usage: see the docstring")


if __name__ == "__main__":
    main()
