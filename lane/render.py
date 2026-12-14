"""render.py: the only code that turns data/site_state.json into page HTML. Deterministic, standard library only.

Used by the desk build (release/make_public.py imports the copy in release/public_repo/lane/) and by lane/validate.py
in the public repo, which re-renders every <!--auto:KEY--> region and compares. A routine that edits its desk copy
of this file cannot make the public validator accept the result: the validator uses its own pinned copy.
"""
import html, json, re

STATUS_KO = {"drafted": "작성", "submitted": "접수", "received": "접수 완료", "extended": "기간 연장", "decided": "결정",
             "appealed": "이의신청", "closed": "종결"}


def _d(v):
    return html.escape(v) if v else "—"


def canonical(state):
    return json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def regions(state):
    """Every renderable region: KEY -> HTML. The build and the validator both call this."""
    out = {"site.last_checked": _d(state["site"]["last_checked"])}
    reqs = state.get("requests", [])
    head_en = "<table><thead><tr><th>Request</th><th>Agency</th><th>Filed</th><th>Status</th><th>Decision due</th><th>Decision</th><th>Decided</th><th>Appeal by</th></tr></thead><tbody>"
    head_ko = "<table><thead><tr><th>청구</th><th>기관</th><th>청구일</th><th>상태</th><th>결정 기한</th><th>결정</th><th>결정일</th><th>이의신청 기한</th></tr></thead><tbody>"
    rows_en, rows_ko = [], []
    for r in reqs:
        due = r.get("extended_due") or r.get("decision_due")
        rows_en.append(f"<tr><td>{html.escape(r['id'])}</td><td>{html.escape(r['agency'])}</td><td>{_d(r.get('filed'))}</td><td>{html.escape(r['status'])}</td>"
                       f"<td>{_d(due)}</td><td>{html.escape(r.get('decision_type') or 'pending')}</td><td>{_d(r.get('decision_date'))}</td><td>{_d(r.get('appeal_deadline'))}</td></tr>")
        rows_ko.append(f"<tr><td>{html.escape(r['id'])}</td><td>{html.escape(r['agency'])}</td><td>{_d(r.get('filed'))}</td><td>{html.escape(STATUS_KO.get(r['status'], r['status']))}</td>"
                       f"<td>{_d(due)}</td><td>{html.escape(r.get('decision_type') or 'pending')}</td><td>{_d(r.get('decision_date'))}</td><td>{_d(r.get('appeal_deadline'))}</td></tr>")
    out["requests.en"] = head_en + "".join(rows_en) + "</tbody></table>"
    out["requests.ko"] = head_ko + "".join(rows_ko) + "</tbody></table>"
    w = sorted(state.get("watch", []), key=lambda x: (x["date"], x["id"]))
    def wrow(x, lang):
        title = x["title_en"] if lang == "en" else x["title_ko"]
        lab = ""
        if x.get("auto_added"):
            lab = f' <span class="auto">(auto-added {html.escape(x["auto_added"])})</span>' if lang == "en" else f' <span class="auto">(자동 추가 {html.escape(x["auto_added"])})</span>'
        return f"<tr><td>{html.escape(x['date'])}</td><td>{html.escape(title)}{lab}</td><td><a href=\"sources.html\">{html.escape(x['source'])}</a></td></tr>"
    out["watch.en"] = "<table><thead><tr><th>Date</th><th>What to watch</th><th>Source</th></tr></thead><tbody>" + "".join(wrow(x, "en") for x in w) + "</tbody></table>"
    out["watch.ko"] = "<table><thead><tr><th>날짜</th><th>지켜볼 일정</th><th>출처</th></tr></thead><tbody>" + "".join(wrow(x, "ko") for x in w) + "</tbody></table>"
    rl = state.get("rows", {})
    out["rows.en"] = "<p class=\"meta\">Row last checked: " + ", ".join(f"{html.escape(k)} {_d(rl[k].get('last_checked'))}" for k in sorted(rl)) + ".</p>"
    out["rows.ko"] = "<p class=\"meta\">행별 최근 점검: " + ", ".join(f"{html.escape(k)} {_d(rl[k].get('last_checked'))}" for k in sorted(rl)) + ".</p>"
    return out


def wrap(key, inner):
    return f"<!--auto:{key}-->{inner}<!--/auto:{key}-->"


def fill(page_html, state):
    """Replace @@AUTO:KEY@@ placeholders (a whole <p> for block regions, inline otherwise) with wrapped regions."""
    r = regions(state)
    for k, v in r.items():
        page_html = page_html.replace(f"<p>@@AUTO:{k}@@</p>", wrap(k, v)).replace(f"@@AUTO:{k}@@", wrap(k, v))
    if "@@AUTO:" in page_html:
        raise ValueError("unknown @@AUTO:...@@ placeholder in page")
    return page_html


# Regions that only say when something was last checked. A new check date is not a change to the page: Google uses
# lastmod only when it is "consistently and verifiably accurate" (Search Central, "Build and submit a sitemap").
CHECK_DATE_REGIONS = ("site.last_checked", "rows.en", "rows.ko")


def page_content(page_html):
    """The page with its check-date regions emptied: what counts as the page's content for lastmod."""
    for k in CHECK_DATE_REGIONS:
        page_html = re.sub(rf"<!--auto:{re.escape(k)}-->.*?<!--/auto:{re.escape(k)}-->", f"<!--auto:{k}--><!--/auto:{k}-->", page_html, flags=re.S)
    return page_html


def old_lastmods(sitemap_xml, live_url):
    """{page out-name: lastmod} from a published sitemap.xml ('' maps to index.html)."""
    out = {}
    for loc, lm in re.findall(r"<loc>([^<]*)</loc><lastmod>([^<]*)</lastmod>", sitemap_xml or ""):
        if loc.startswith(live_url):
            out[loc[len(live_url):] or "index.html"] = lm
    return out


def sitemap_lastmod(out_name, old_html, new_html, old_lastmod, state):
    """A page keeps its published lastmod while its content is unchanged; a changed or new page gets the date of the
    check that produced it (site.last_checked). Deterministic: a rebuild of the published state changes nothing."""
    if old_html is not None and old_lastmod and page_content(old_html) == page_content(new_html):
        return old_lastmod
    return state["site"]["last_checked"]
