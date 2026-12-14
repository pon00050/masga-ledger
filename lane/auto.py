"""auto.py: the auto-publish lane, run by .github/workflows/auto.yml in the PUBLIC repo (this file is its pinned copy).

python -I -B -X utf8 pub/lane/auto.py --desk DESK_CLONE --pub PUBLIC_CLONE --switch on|off [--dry-run] [--simulate-mismatch]
                                      [--branch auto/NAME] [--max-day 3] [--max-week 10]

For each desk branch auto/*:
  1. files check FIRST (before running any desk code): only data/site_state.json may differ from the last published desk
     commit, else GATED. So the desk tools that run next are exactly the already-published, reviewed ones.
  2. every existing gate (desk tools/ci_checks.sh), then lane/validate.py "all" (data + rebuilt public tree).
  3. kill switch off, or the rate limit reached -> GATED.
  4. AUTO: push the build (deploy key), wait for Pages, verify the live fingerprints. On a mismatch, revert to the previous
     published commit, push, and fail the job (GitHub emails the owner). On success, merge the branch into desk main and log it.
  5. GATED: the branch is renamed proposal/auto-gated-<name> (the desk's proposal workflow opens a PR for the code).
     REJECT: the branch is left as is, logged, and the job fails so the owner is emailed.
Every outcome is appended to desk heartbeat:auto/events.jsonl, and publishes to auto/published.jsonl (read by the weekly digest).
"""
import argparse, datetime, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time

HERE = pathlib.Path(__file__).resolve().parent


def sh(*a, cwd=None, check=True, capture=True):
    r = subprocess.run(list(a), cwd=cwd, capture_output=capture, text=True, encoding="utf-8")
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(a)} -> {r.returncode}: {r.stdout[-400:]} {r.stderr[-400:]}")
    return r


def last_published_desk_sha(pub):
    for line in sh("git", "log", "--format=%s", "-n", "50", cwd=pub).stdout.splitlines():
        m = re.search(r"from desk ([0-9a-f]{7,40})", line)
        if m:
            return m.group(1)
    raise RuntimeError("no 'from desk <sha>' in the public history")


def auto_count(pub, since):
    out = sh("git", "log", f"--since={since}", "--format=%B%x00", cwd=pub).stdout
    return sum(1 for msg in out.split("\x00") if "Auto-Publish: " in msg and "Revert" not in msg.split("\n")[0])


def log_event(desk, rec, fname):
    """Append one JSON line to heartbeat:auto/<fname> in the desk repo (deploy key push; retried on conflict)."""
    with tempfile.TemporaryDirectory() as td:
        wt = pathlib.Path(td) / "hb"
        sh("git", "fetch", "-q", "origin", "heartbeat", cwd=desk)
        sh("git", "worktree", "add", "-q", "--detach", str(wt), "FETCH_HEAD", cwd=desk)
        try:
            for attempt in range(3):
                p = wt / "auto" / fname
                p.parent.mkdir(exist_ok=True)
                with open(p, "a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                sh("git", "add", "auto", cwd=wt)
                sh("git", "-c", "user.name=masga-ledger auto lane", "-c", "user.email=8250007+pon00050@users.noreply.github.com",
                   "commit", "-q", "-m", f"auto lane: {rec.get('outcome')} {rec.get('id', '')}", cwd=wt)
                if sh("git", "push", "-q", "origin", "HEAD:heartbeat", cwd=wt, check=False).returncode == 0:
                    return
                sh("git", "fetch", "-q", "origin", "heartbeat", cwd=wt)
                sh("git", "reset", "-q", "--hard", "FETCH_HEAD", cwd=wt)
            raise RuntimeError("could not append to heartbeat after 3 tries")
        finally:
            sh("git", "worktree", "remove", "--force", str(wt), cwd=desk, check=False)


def live_matches(pub_dir, tries, wait):
    sys.path.insert(0, str(pathlib.Path(pub_dir).parent / "release"))
    import urllib.request
    sums = [l.split("  ", 1) for l in (pathlib.Path(pub_dir) / "docs" / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines() if l]
    site = json.loads((pathlib.Path(pub_dir).parent / "release" / "site.json").read_text(encoding="utf-8"))["live_url"]
    import hashlib
    for t in range(tries):
        bad = []
        for h, rel in sums:
            try:
                body = urllib.request.urlopen(site + rel + f"?v={time.time():.0f}", timeout=20).read()
                if hashlib.sha256(body).hexdigest() != h:
                    bad.append(rel)
            except Exception:
                bad.append(rel)
        if not bad:
            return True
        time.sleep(wait)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--desk", required=True); ap.add_argument("--pub", required=True); ap.add_argument("--switch", default="off")
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--simulate-mismatch", action="store_true")
    ap.add_argument("--branch", default=""); ap.add_argument("--max-day", type=int, default=3); ap.add_argument("--max-week", type=int, default=10)
    ap.add_argument("--live-tries", type=int, default=30); ap.add_argument("--live-wait", type=int, default=20)
    a = ap.parse_args()
    desk, pub = pathlib.Path(a.desk).resolve(), pathlib.Path(a.pub).resolve()
    now = datetime.datetime.now(datetime.timezone.utc)
    if a.branch:
        branches = [a.branch]
    else:
        refs = sh("git", "ls-remote", "origin", "refs/heads/auto/*", cwd=desk).stdout.split()
        branches = [r.replace("refs/heads/", "") for r in refs[1::2]]
    summary, failed = [], False
    for br in branches:
        pid = f"auto-{now:%Y%m%d-%H%M}-{re.sub(r'[^a-z0-9-]', '-', br.split('/', 1)[1].lower())[:30]}"
        rec = {"id": pid, "utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "branch": br, "dry_run": a.dry_run}
        base = last_published_desk_sha(pub)
        sh("git", "fetch", "-q", "origin", f"{br}:refs/remotes/origin/{br}", "main", cwd=desk)
        head = sh("git", "rev-parse", f"origin/{br}", cwd=desk).stdout.strip()
        rec.update(base=base, head=head[:12])
        # files check: everything except data/site_state.json must equal the last published desk commit
        changed = sh("git", "diff", "--name-only", base, head, cwd=desk).stdout.split()
        live_state = (pub / "data" / "site_state.json").read_text(encoding="utf-8")
        head_state = sh("git", "show", f"{head}:data/site_state.json", cwd=desk).stdout
        changed = [p for p in changed if p != "data/site_state.json"] + (["data/site_state.json"] if head_state != live_state else [])
        work = pathlib.Path(tempfile.mkdtemp())
        (work / "changed.txt").write_text("\n".join(changed) + "\n", encoding="utf-8")
        verdict, reasons = None, []
        if any(p != "data/site_state.json" for p in changed) or not changed:
            verdict, reasons = "GATED", [f"files outside the allowlist: {[p for p in changed if p != 'data/site_state.json'][:8]}" if changed else "no change"]
        else:
            sh("git", "checkout", "-q", "--detach", head, cwd=desk)
            # compare with what is LIVE (the public repo's data), not with the last published desk commit: after a /revert
            # the two differ, and diffing against the desk commit would make every later auto-publish GATED
            shutil.copy(pub / "data" / "site_state.json", work / "old.json")
            shutil.copytree(pub, work / "oldpub", ignore=shutil.ignore_patterns(".git"))
            if (desk / "public").exists():
                shutil.rmtree(desk / "public")
            shutil.copytree(pub, desk / "public", symlinks=True)
            gates = sh("bash", "tools/ci_checks.sh", base, cwd=desk, check=False)
            if gates.returncode != 0:
                verdict, reasons = "GATED", ["an existing gate failed: see ci_report.md"]
                rec["gates"] = (desk / "ci_report.md").read_text(encoding="utf-8")[-1500:] if (desk / "ci_report.md").exists() else ""
            else:
                v = sh(sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "validate.py"), "all", str(work / "changed.txt"), str(work / "old.json"),
                       str(desk / "data" / "site_state.json"), str(pub / "data" / "sources.csv"), str(work / "oldpub"), str(desk / "public"), check=False)
                out = json.loads(v.stdout.strip().splitlines()[-1])
                verdict, reasons = out["verdict"], out["reasons"]
        if verdict == "AUTO" and a.switch != "on":
            verdict, reasons = "GATED", ["kill switch AUTO_PUBLISH is off"]
        if verdict == "AUTO" and (auto_count(pub, "24 hours ago") >= a.max_day or auto_count(pub, "7 days ago") >= a.max_week):
            verdict, reasons = "GATED", [f"rate limit reached ({a.max_day}/day, {a.max_week}/week)"]
        rec.update(verdict=verdict, reasons=reasons)
        if a.dry_run:
            rec["outcome"] = f"dry-run {verdict}"
            summary.append(rec); continue
        if verdict == "REJECT":
            rec["outcome"] = "rejected"; failed = True
            log_event(desk, rec, "events.jsonl"); summary.append(rec); continue
        if verdict == "GATED":
            sh("git", "push", "-q", "origin", f"{head}:refs/heads/proposal/auto-gated-{br.split('/', 1)[1]}", f":refs/heads/{br}", cwd=desk)
            rec["outcome"] = "gated (now a proposal branch)"
            log_event(desk, rec, "events.jsonl"); summary.append(rec); continue
        # AUTO: publish
        dp = desk / "public"
        sh("git", "-c", "user.name=Jisoo Yi", "-c", "user.email=8250007+pon00050@users.noreply.github.com", "add", "-A", cwd=dp)
        sh("git", "-c", "user.name=Jisoo Yi", "-c", "user.email=8250007+pon00050@users.noreply.github.com", "commit", "-q", "-m",
           f"Auto-publish {pid} from desk {head[:7]}", "-m", f"Auto-Publish: {pid}\nDesk-Branch: {br}", cwd=dp)
        prev = sh("git", "rev-parse", "HEAD~1", cwd=dp).stdout.strip()
        sh("git", "push", "-q", "origin", "HEAD:main", cwd=dp)
        ok = (not a.simulate_mismatch) and live_matches(dp, a.live_tries, a.live_wait)
        if not ok:
            sh("git", "-c", "user.name=Jisoo Yi", "-c", "user.email=8250007+pon00050@users.noreply.github.com", "revert", "--no-edit", "HEAD", cwd=dp)
            sh("git", "push", "-q", "origin", "HEAD:main", cwd=dp)
            rec["outcome"] = "auto-reverted (live site did not match" + (", simulated" if a.simulate_mismatch else "") + f"); restored {prev[:7]}"
            rec["reverted_live_ok"] = live_matches(dp, a.live_tries, a.live_wait)
            failed = True
            log_event(desk, rec, "events.jsonl"); summary.append(rec); continue
        sh("git", "checkout", "-q", "main", cwd=desk); sh("git", "reset", "-q", "--hard", "origin/main", cwd=desk)
        sh("git", "-c", "user.name=masga-ledger auto lane", "-c", "user.email=8250007+pon00050@users.noreply.github.com",
           "merge", "-q", "--no-ff", head, "-m", f"Auto-published {pid}", cwd=desk)
        sh("git", "push", "-q", "origin", "HEAD:main", f":refs/heads/{br}", cwd=desk)
        old = json.loads((work / "old.json").read_text(encoding="utf-8")); new = json.loads((desk / "data" / "site_state.json").read_text(encoding="utf-8"))
        rec.update(outcome="published", public_commit=sh("git", "rev-parse", "--short", "HEAD", cwd=dp).stdout.strip(),
                   changes=[k for k in ("site", "rows", "requests", "watch") if old.get(k) != new.get(k)],
                   sources=sorted({x["source"] for x in new.get("watch", [])[len(old.get("watch", [])):]}),
                   revert=f"/revert {pid}")
        log_event(desk, rec, "published.jsonl"); log_event(desk, rec, "events.jsonl"); summary.append(rec)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    pathlib.Path(os.environ.get("GITHUB_STEP_SUMMARY", "/dev/null")).open("a", encoding="utf-8").write(
        "## Auto lane\n```json\n" + json.dumps(summary, ensure_ascii=False, indent=1) + "\n```\n")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
