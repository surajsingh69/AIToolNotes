"""AIToolNotes Organic Google Search Growth Engine.

Audits, repairs, clusters, and tracks AIToolNotes for sustainable Google Search growth:
1. Full technical & content audit (Blogger live posts/pages, HTML head/theme, broken links).
2. Google Search Console & GA4 analytics ingestion (API when authorized + CSV drop-in exports).
3. Low-competition, high-intent keyword gap research (Google Suggest + cluster balance).
4. Safe, idempotent live Blogger repairs (revert 0-word & duplicate bloat, fix 404/empty links,
   convert body <h1>-><h2>, assign topical cluster labels, build cluster pillar internal links).
5. Daily KPI tracking & markdown changelog (`seo_reports/metrics_history.json` & `daily_seo_log.md`).
"""

from __future__ import annotations

import argparse
import csv
import glob
import html
import json
import os
import re
import time
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from google_indexing import fetch_live_sitemap_urls, sync_local_sitemap_snapshot
from seo_utils import (
    TOPICAL_CLUSTERS,
    assign_topic_cluster,
    discover_low_competition_keywords,
    is_off_topic_candidate,
)


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BLOG_URL = "https://aitoolnotes.blogspot.com"
BLOG_ID = os.getenv("BLOG_ID", "7352205941047679763").strip() or "7352205941047679763"

REPORTS_DIR = os.path.join(BASE_DIR, "seo_reports")
ANALYTICS_DIR = os.path.join(BASE_DIR, "analytics_exports")
METRICS_HISTORY_FILE = os.path.join(REPORTS_DIR, "metrics_history.json")
DAILY_LOG_FILE = os.path.join(REPORTS_DIR, "daily_seo_log.md")
OPPORTUNITIES_FILE = os.path.join(REPORTS_DIR, "keyword_opportunities.json")
POSTED_FILE = os.path.join(BASE_DIR, "posted_titles.json")
TOKEN_FILE = os.path.join(BASE_DIR, "token.json")
CREDS_FILE = os.path.join(BASE_DIR, "credentials.json")

BLOGGER_SCOPES = ["https://www.googleapis.com/auth/blogger"]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/140.0 Safari/537.36"
    )
}

# Known historical broken URLs -> verified live target URLs.
KNOWN_BROKEN_URL_REMAPS: dict[str, str] = {
    "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-coding-assistant-2026.html": (
        "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-coding-assistants-2026-top.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-tools-2026.html": (
        "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-tools-2026-top-50-no-cost.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-tools-for-content-marketing-2026.html": (
        "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-tools-for-content.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/11/runway-ml-free-tier-what-you-actually.html": (
        "https://aitoolnotes.blogspot.com/2026/11/runway-ml-free-tier-what-you-actually_0589507082.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/11/runway-ml-free-tier-what-you-actually_64.html": (
        "https://aitoolnotes.blogspot.com/2026/11/runway-ml-free-tier-what-you-actually_0589507082.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-video-generator-2026-top.html": (
        "https://aitoolnotes.blogspot.com/2026/11/best-free-ai-video-generator-2026-top_01999763042.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/10/ai-agents-for-business-workflow.html": (
        "https://aitoolnotes.blogspot.com/2026/11/ai-agents-for-business-workflow.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/11/ai-coding-agents-comparison-best-tools.html": (
        "https://aitoolnotes.blogspot.com/2026/11/ai-coding-agents-comparison-best-tools_01081882759.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/11/ai-coding-agents-comparison-best-tools_51.html": (
        "https://aitoolnotes.blogspot.com/2026/11/ai-coding-agents-comparison-best-tools_01081882759.html"
    ),
    "https://aitoolnotes.blogspot.com/2026/10/ai-avatar-video-for-marketing-best.html": (
        "https://aitoolnotes.blogspot.com/2026/11/ai-avatar-video-for-marketing-best.html"
    ),
}

# Exact duplicate Blogger post IDs confirmed to duplicate canonical clean-slug articles.
EXACT_DUPLICATE_POST_IDS: set[str] = {
    "7162400261880059775",  # Best Free AI Tools for Teachers 2026 (_0886168801 copy)
    "1155040334258634437",  # Best Free AI Tools for Teachers 2026 (_01041411034 copy)
    "7546819389009077142",  # Free AI Tools for Content Creators 2026: Complete Guide (_0399860845 shorter copy)
}


# ---------------------------------------------------------------------------
# BLOGGER CLIENT (uses AuthorizedSession/requests for pooled HTTPS + timeouts)
# ---------------------------------------------------------------------------

BLOGGER_API_ROOT = "https://www.googleapis.com/blogger/v3"


def get_blogger_session() -> AuthorizedSession:
    """Return authenticated AuthorizedSession (requests) for reliable pooled Blogger API v3 calls."""
    if not os.path.exists(TOKEN_FILE):
        raise RuntimeError(f"Missing {TOKEN_FILE}; Blogger API access unavailable.")
    creds = Credentials.from_authorized_user_file(TOKEN_FILE, BLOGGER_SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        else:
            raise RuntimeError("Blogger token expired and has no refresh_token.")
    return AuthorizedSession(creds)


def _blogger_request(session: AuthorizedSession, method: str, path: str, **kwargs) -> dict:
    """Execute a Blogger API v3 REST request with bounded retries and timeout."""
    url = f"{BLOGGER_API_ROOT}{path}"
    kwargs.setdefault("timeout", 25)
    for attempt in range(5):
        try:
            resp = session.request(method, url, **kwargs)
            resp.raise_for_status()
            return resp.json() if resp.text.strip() else {}
        except Exception:
            if attempt == 4:
                raise
            time.sleep(min(8.0, 1.5 * (attempt + 1)))
    return {}


def fetch_all_blogger_posts(session: AuthorizedSession, blog_id: str = BLOG_ID, status: str = "LIVE") -> list[dict]:
    """Fetch all Blogger posts for a given status."""
    items: list[dict] = []
    page_token = None
    while True:
        params = {
            "status": status,
            "maxResults": 50,
            "fetchBodies": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        resp = _blogger_request(session, "GET", f"/blogs/{blog_id}/posts", params=params)
        items.extend(resp.get("items", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return items


def fetch_public_posts_feed(blog_url: str = BLOG_URL) -> list[dict]:
    """Fallback read-only post fetch via public Blogger JSON feed (no OAuth required)."""
    entries: list[dict] = []
    start = 1
    while True:
        url = f"{blog_url.rstrip('/')}/feeds/posts/default?alt=json&start-index={start}&max-results=150"
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        batch = resp.json().get("feed", {}).get("entry", [])
        if not batch:
            break
        for e in batch:
            title = (e.get("title") or {}).get("$t", "").strip()
            content = (e.get("content") or {}).get("$t", "") or (e.get("summary") or {}).get("$t", "")
            post_url = next(
                (l.get("href", "") for l in e.get("link", []) if l.get("rel") == "alternate"),
                "",
            )
            labels = [c.get("term", "") for c in e.get("category", []) if c.get("term")]
            raw_id = (e.get("id") or {}).get("$t", "")
            post_id = raw_id.rsplit("post-", 1)[-1] if "post-" in raw_id else raw_id
            entries.append({
                "id": post_id,
                "title": title,
                "content": content,
                "url": post_url,
                "published": (e.get("published") or {}).get("$t", ""),
                "labels": labels,
            })
        if len(batch) < 150:
            break
        start += 150
    return entries


# ---------------------------------------------------------------------------
# TECHNICAL HTML & ANALYTICS AUDIT
# ---------------------------------------------------------------------------

def audit_live_html_technical(sample_post_url: str | None = None) -> dict:
    """Inspect homepage and sample post HTML for technical SEO health."""
    report = {
        "homepage_status": 0,
        "homepage_ttfb_s": None,
        "homepage_bytes": 0,
        "ga4_installed": False,
        "monetag_script_detected": False,
        "adsense_detected": False,
        "robots_txt_ok": False,
        "sitemap_urls_count": 0,
        "post_meta_description_unique": False,
        "post_title_is_h1": False,
        "issues": [],
    }

    try:
        r = requests.get(f"{BLOG_URL}/", headers=HEADERS, timeout=20)
        report["homepage_status"] = r.status_code
        report["homepage_ttfb_s"] = round(r.elapsed.total_seconds(), 2)
        report["homepage_bytes"] = len(r.text)
        report["ga4_installed"] = bool(re.search(r"G-[A-Z0-9]{6,}|googletagmanager\.com/gtag/js", r.text))
        report["monetag_script_detected"] = "quge5.com" in r.text or 'name="monetag"' in r.text or "name='monetag'" in r.text
        report["adsense_detected"] = "adsbygoogle" in r.text or "ca-pub-" in r.text
        if not report["ga4_installed"]:
            report["issues"].append("GA4 tracking tag (G-...) is missing from live Blogger HTML.")
        if report["monetag_script_detected"]:
            report["issues"].append("Third-party Monetag script (quge5.com) is loaded in theme HTML, hurting CWV & AdSense UX.")
    except Exception as e:
        report["issues"].append(f"Homepage HTTP audit error: {e}")

    try:
        rb = requests.get(f"{BLOG_URL}/robots.txt", headers=HEADERS, timeout=15)
        report["robots_txt_ok"] = rb.status_code == 200 and "sitemap:" in rb.text.lower()
    except Exception:
        pass

    try:
        report["sitemap_urls_count"] = len(fetch_live_sitemap_urls())
    except Exception:
        pass

    if sample_post_url:
        try:
            pr = requests.get(sample_post_url, headers=HEADERS, timeout=20)
            soup = BeautifulSoup(pr.text, "html.parser")
            meta_desc = soup.find("meta", attrs={"name": "description"})
            h1_texts = [h.get_text(" ", strip=True) for h in soup.find_all("h1")]
            report["post_meta_description_unique"] = bool(meta_desc and (meta_desc.get("content") or "").strip())
            report["post_title_is_h1"] = any(
                txt.lower() != "aitoolnotes" and len(txt) > 12 for txt in h1_texts
            )
            if not report["post_meta_description_unique"]:
                report["issues"].append("Individual post pages lack a unique <meta name='description'> tag.")
            if not report["post_title_is_h1"]:
                report["issues"].append("Theme uses <h3> for post titles and reserves <h1> solely for header logo.")
        except Exception as e:
            report["issues"].append(f"Sample post HTTP check error: {e}")

    return report


def load_gsc_and_ga4_metrics() -> dict:
    """
    Collect Google Search Console and GA4 metrics from:
    1. Authorized Google APIs (if GSC_SITE_URL / GA4_PROPERTY_ID & credentials exist), OR
    2. CSV exports dropped into `analytics_exports/` (Pages.csv, Queries.csv, ga4_pages.csv).
    """
    summary = {
        "gsc_source": "not_configured",
        "ga4_source": "not_configured",
        "gsc_totals": {"clicks": 0, "impressions": 0, "avg_ctr": 0.0, "avg_position": 0.0},
        "low_ctr_opportunities": [],
        "striking_distance_queries": [],
        "ga4_top_pages": [],
        "setup_notes": [],
    }

    # Check CSV exports in analytics_exports/ first (zero-cost, zero-extra-OAuth)
    if os.path.isdir(ANALYTICS_DIR):
        pages_csv = next(iter(glob.glob(os.path.join(ANALYTICS_DIR, "*Pages*.csv"))), None)
        queries_csv = next(iter(glob.glob(os.path.join(ANALYTICS_DIR, "*Queries*.csv"))), None)
        ga4_csv = next(iter(glob.glob(os.path.join(ANALYTICS_DIR, "*ga4*.csv"))), None)

        if pages_csv or queries_csv:
            summary["gsc_source"] = "csv_export"
        if pages_csv:
            total_c, total_i = 0, 0
            with open(pages_csv, "r", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    url = row.get("Top pages") or row.get("Page") or row.get("URL") or ""
                    clicks = int(float(row.get("Clicks", 0) or 0))
                    imps = int(float(row.get("Impressions", 0) or 0))
                    ctr_raw = str(row.get("CTR", "0")).replace("%", "").strip()
                    ctr = float(ctr_raw or 0)
                    pos = float(row.get("Position", 0) or 0)
                    total_c += clicks
                    total_i += imps
                    if imps >= 50 and ctr < 2.0:
                        summary["low_ctr_opportunities"].append({
                            "url": url, "impressions": imps, "clicks": clicks, "ctr": ctr, "position": pos,
                        })
            summary["gsc_totals"]["clicks"] = total_c
            summary["gsc_totals"]["impressions"] = total_i
            if total_i:
                summary["gsc_totals"]["avg_ctr"] = round((total_c / total_i) * 100, 2)

        if queries_csv:
            with open(queries_csv, "r", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    q = row.get("Top queries") or row.get("Query") or ""
                    pos = float(row.get("Position", 0) or 0)
                    imps = int(float(row.get("Impressions", 0) or 0))
                    clicks = int(float(row.get("Clicks", 0) or 0))
                    if 4.0 <= pos <= 22.0 and imps >= 10:
                        summary["striking_distance_queries"].append({
                            "query": q, "position": pos, "impressions": imps, "clicks": clicks,
                        })

        if ga4_csv:
            summary["ga4_source"] = "csv_export"
            with open(ga4_csv, "r", encoding="utf-8-sig") as f:
                for row in list(csv.DictReader(f))[:15]:
                    summary["ga4_top_pages"].append(dict(row))

    # Check if Google Search Console API credentials are available via env SA JSON
    gsc_site = os.getenv("GSC_SITE_URL", "").strip()
    sa_json = os.getenv("GOOGLE_INDEXING_SA_JSON", "").strip()
    if summary["gsc_source"] == "not_configured" and gsc_site and sa_json:
        try:
            from google.oauth2 import service_account

            sa_info = json.loads(sa_json)
            creds = service_account.Credentials.from_service_account_info(
                sa_info,
                scopes=["https://www.googleapis.com/auth/webmasters.readonly"],
            )
            gsc = build("searchconsole", "v1", credentials=creds)
            end_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            resp = gsc.searchanalytics().query(
                siteUrl=gsc_site,
                body={"startDate": "2026-10-01", "endDate": end_date, "dimensions": ["query"], "rowLimit": 50},
            ).execute()
            rows = resp.get("rows", [])
            summary["gsc_source"] = "api"
            summary["gsc_totals"]["clicks"] = sum(int(r.get("clicks", 0)) for r in rows)
            summary["gsc_totals"]["impressions"] = sum(int(r.get("impressions", 0)) for r in rows)
            for r in rows:
                pos = r.get("position", 0)
                if 4.0 <= pos <= 22.0:
                    summary["striking_distance_queries"].append({
                        "query": (r.get("keys") or [""])[0],
                        "position": round(pos, 1),
                        "impressions": int(r.get("impressions", 0)),
                        "clicks": int(r.get("clicks", 0)),
                    })
        except Exception as e:
            summary["setup_notes"].append(f"GSC API unavailable ({e}). Drop Search Console CSVs into analytics_exports/ or grant service account GSC Read access.")

    if summary["gsc_source"] == "not_configured":
        summary["setup_notes"].append(
            "No Search Console data found locally (token.json only has Blogger scope). "
            "Either export Queries.csv/Pages.csv into analytics_exports/ or add GSC service account."
        )
    if summary["ga4_source"] == "not_configured":
        summary["setup_notes"].append(
            "No GA4 property/export connected yet; install GA4 tag in Blogger Theme first."
        )

    return summary


# ---------------------------------------------------------------------------
# CONTENT AUDIT & LIVE REPAIRS
# ---------------------------------------------------------------------------

def audit_posts_dataset(posts: list[dict]) -> dict:
    """Analyze a list of Blogger post dicts cleanly (reused by both live audit and unit tests)."""
    all_urls = {p.get("url", "").strip() for p in posts if p.get("url")}
    empty_urls: set[str] = set()
    post_word_counts: dict[str, int] = {}

    for p in posts:
        raw = p.get("content", "") or ""
        wc = len(BeautifulSoup(raw, "html.parser").get_text(" ", strip=True).split())
        post_word_counts[p.get("id", "")] = wc
        if wc == 0 and p.get("url"):
            empty_urls.add(p["url"].strip())

    empty_posts = []
    thin_posts = []
    zero_internal = []
    unlabeled = []
    missing_faq = []
    broken_links = []
    empty_target_links = []
    cluster_counts: Counter = Counter()
    duplicate_clusters: dict[str, list[dict]] = {}

    for p in posts:
        pid = p.get("id", "")
        title = (p.get("title") or "").strip()
        url = (p.get("url") or "").strip()
        labels = p.get("labels") or []
        wc = post_word_counts.get(pid, 0)
        soup = BeautifulSoup(p.get("content", "") or "", "html.parser")

        cluster_info = assign_topic_cluster(title, labels, soup.get_text(" ", strip=True))
        if wc > 0:
            cluster_counts[cluster_info["cluster_key"]] += 1

        if wc == 0:
            empty_posts.append({"id": pid, "title": title, "url": url})
            continue
        if wc < 500:
            thin_posts.append({"id": pid, "title": title, "url": url, "words": wc})

        h2s = [h.get_text(" ", strip=True).lower() for h in soup.find_all("h2")]
        if not any("faq" in h or "frequently asked" in h or "questions" in h for h in h2s):
            missing_faq.append(pid)
        if not labels:
            unlabeled.append(pid)

        internal_links = []
        for a in soup.find_all("a"):
            href = (a.get("href") or "").strip()
            if "aitoolnotes.blogspot.com" not in href:
                continue
            internal_links.append(href)
            if href in empty_urls:
                empty_target_links.append({"source_id": pid, "source_title": title, "target": href})
            elif (
                href not in all_urls
                and "/p/" not in href
                and href.rstrip("/") != BLOG_URL
                and "/tools" not in href
            ):
                broken_links.append({"source_id": pid, "source_title": title, "target": href})

        if len(internal_links) == 0:
            zero_internal.append({"id": pid, "title": title, "url": url})

        norm = re.sub(r"[^a-z0-9 ]", " ", title.lower())
        norm = re.sub(
            r"\b(2026|2027|complete|guide|review|detailed|best|free|top|picks|for|and|the|to|in)\b",
            " ",
            norm,
        )
        norm_key = " ".join(norm.split())
        if norm_key:
            duplicate_clusters.setdefault(norm_key, []).append({"id": pid, "title": title, "words": wc, "url": url})

    nonempty_wcs = [wc for wc in post_word_counts.values() if wc > 0]
    cannibals = {k: v for k, v in duplicate_clusters.items() if len(v) > 1}

    return {
        "total_live": len(posts),
        "empty_count": len(empty_posts),
        "nonempty_count": len(nonempty_wcs),
        "avg_words": round(sum(nonempty_wcs) / len(nonempty_wcs)) if nonempty_wcs else 0,
        "thin_count": len(thin_posts),
        "zero_internal_count": len(zero_internal),
        "unlabeled_count": len(unlabeled),
        "missing_faq_count": len(missing_faq),
        "broken_404_links_count": len(broken_links),
        "links_to_empty_count": len(empty_target_links),
        "duplicate_clusters_count": len(cannibals),
        "cluster_distribution": dict(cluster_counts),
        "empty_posts": empty_posts,
        "thin_posts": thin_posts,
        "broken_links": broken_links,
        "empty_target_links": empty_target_links,
        "cannibal_clusters": cannibals,
    }


def build_url_remap_lookup(posts: list[dict], empty_urls: set[str]) -> dict[str, str]:
    """Build deterministic old/broken URL -> live non-empty URL map."""
    remap = dict(KNOWN_BROKEN_URL_REMAPS)
    live_nonempty = [
        p for p in posts
        if p.get("url") and p["url"].strip() not in empty_urls and p.get("id") not in EXACT_DUPLICATE_POST_IDS
    ]
    live_by_slug = {
        urlparse(p["url"]).path.rsplit("/", 1)[-1].lower(): p["url"]
        for p in live_nonempty
    }
    for empty_u in empty_urls:
        if empty_u in remap:
            continue
        slug = urlparse(empty_u).path.rsplit("/", 1)[-1].lower()
        base_slug = re.sub(r"_[0-9]+\.html$", ".html", slug)
        if base_slug in live_by_slug and live_by_slug[base_slug] != empty_u:
            remap[empty_u] = live_by_slug[base_slug]
    return remap


def repair_post_html_and_links(
    raw_html: str,
    title: str,
    post_url: str,
    labels: list[str],
    live_nonempty_posts: list[dict],
    dead_urls: set[str],
    url_remap: dict[str, str],
) -> tuple[str, list[str], list[str]]:
    """
    Clean broken/empty internal links, demote inline <h1> -> <h2>, assign cluster labels,
    and ensure relevant cluster pillar + peer internal links exist.
    Returns (updated_html, updated_labels, change_notes).
    """
    changes: list[str] = []
    soup = BeautifulSoup(raw_html or "", "html.parser")

    # 1. Demote any inline <h1> inside post body to <h2>
    h1_tags = soup.find_all("h1")
    if h1_tags:
        for h1 in h1_tags:
            h1.name = "h2"
        changes.append(f"demoted {len(h1_tags)} inline h1")

    # 2. Repair broken URLs & remove links pointing to dead/empty posts
    remapped_count = 0
    removed_dead_count = 0
    for a in list(soup.find_all("a")):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        if href in url_remap and url_remap[href] not in dead_urls and url_remap[href] != post_url:
            a["href"] = url_remap[href]
            remapped_count += 1
        elif href in dead_urls or (
            "aitoolnotes.blogspot.com" in href
            and "/p/" not in href
            and "/tools" not in href
            and href.rstrip("/") != BLOG_URL
            and href not in {p["url"] for p in live_nonempty_posts}
        ):
            parent_li = a.find_parent("li")
            if parent_li and len(parent_li.get_text(" ", strip=True)) <= len(a.get_text(" ", strip=True)) + 5:
                parent_li.decompose()
            else:
                a.unwrap()
            removed_dead_count += 1

    if remapped_count:
        changes.append(f"remapped {remapped_count} broken/old link(s)")
    if removed_dead_count:
        changes.append(f"removed {removed_dead_count} dead link(s)")

    # Remove empty <ul> sections left behind after cleaning dead <li> links
    for ul in list(soup.find_all("ul")):
        if not ul.find("li") and not ul.get_text(strip=True):
            prev = ul.find_previous_sibling("h2")
            if prev and "related" in prev.get_text(" ", strip=True).lower():
                prev.decompose()
            ul.decompose()

    # 3. Assign topical cluster + clean labels
    plain_text = soup.get_text(" ", strip=True)
    cluster = assign_topic_cluster(title, labels, plain_text)
    new_labels = list(labels or [])
    if not new_labels:
        new_labels = [cluster["label"], "AI Tools"]
        changes.append(f"assigned labels {new_labels}")
    elif cluster["label"] not in new_labels and len(new_labels) < 5:
        new_labels.append(cluster["label"])
        changes.append(f"added cluster label '{cluster['label']}'")

    # 4. Add cluster pillar + peer internal links if post has < 2 live internal links
    existing_internal = {
        (a.get("href") or "").strip()
        for a in soup.find_all("a")
        if "aitoolnotes.blogspot.com" in (a.get("href") or "")
    }
    if len(existing_internal) < 2 and live_nonempty_posts:
        picks: list[dict] = []
        pillar_url = cluster["pillar_url"]
        if pillar_url != post_url and pillar_url not in existing_internal:
            picks.append({"title": cluster["pillar_title"], "url": pillar_url})

        title_words = set(re.findall(r"[a-z0-9]{4,}", title.lower()))
        scored_peers = []
        for peer in live_nonempty_posts:
            purl = (peer.get("url") or "").strip()
            if not purl or purl == post_url or purl in existing_internal or purl == pillar_url:
                continue
            peer_cluster = assign_topic_cluster(peer.get("title", ""), peer.get("labels"))
            peer_words = set(re.findall(r"[a-z0-9]{4,}", peer.get("title", "").lower()))
            score = (3.0 if peer_cluster["cluster_key"] == cluster["cluster_key"] else 0.0) + len(title_words & peer_words)
            if score > 0:
                scored_peers.append((score, peer))
        scored_peers.sort(key=lambda x: x[0], reverse=True)
        for _, peer in scored_peers[:3]:
            if len(picks) >= 3:
                break
            picks.append({"title": peer["title"], "url": peer["url"]})

        if picks:
            existing_rel_h2 = next(
                (h for h in soup.find_all("h2") if "related" in h.get_text(" ", strip=True).lower()),
                None,
            )
            if existing_rel_h2:
                ul = existing_rel_h2.find_next_sibling("ul")
                if not ul:
                    ul = soup.new_tag("ul")
                    existing_rel_h2.insert_after(ul)
            else:
                h2 = soup.new_tag("h2")
                h2.string = f"Related Guides in {cluster['cluster_name']}"
                ul = soup.new_tag("ul")
                soup.append(h2)
                soup.append(ul)
            for pick in picks:
                li = soup.new_tag("li")
                a_tag = soup.new_tag("a", href=pick["url"], rel="noopener")
                a_tag.string = pick["title"]
                li.append(a_tag)
                ul.append(li)
            changes.append(f"added {len(picks)} cluster internal link(s)")

    return str(soup), new_labels[:5], changes


def repair_live_site(dry_run: bool = False, repair_links_only: bool = False) -> dict:
    """Execute safe, idempotent live Blogger cleanup & cluster linking."""
    session = get_blogger_session()
    posts = fetch_all_blogger_posts(session, BLOG_ID, status="LIVE")
    drafts = fetch_all_blogger_posts(session, BLOG_ID, status="DRAFT")

    summary = {
        "reverted_empty": 0,
        "reverted_duplicates": 0,
        "reverted_offtopic": 0,
        "repaired_pages": 0,
        "updated_posts": 0,
        "actions": [],
    }

    # Include already-drafted URLs in dead_urls so any live link to them gets cleaned/remapped
    empty_posts = []
    empty_urls: set[str] = {
        (d.get("url") or "").strip() for d in drafts if d.get("url")
    }
    for p in posts:
        wc = len(BeautifulSoup(p.get("content", "") or "", "html.parser").get_text(" ", strip=True).split())
        if wc == 0:
            empty_posts.append(p)
            if p.get("url"):
                empty_urls.add(p["url"].strip())

    # 1. Revert 0-word empty posts, confirmed exact duplicate copies, & off-topic posts
    reverted_ids: set[str] = set()
    if not repair_links_only:
        for p in empty_posts:
            pid = p["id"]
            if dry_run:
                summary["actions"].append(f"[DRY RUN] Would revert 0w post: {p.get('title')}")
                reverted_ids.add(pid)
                summary["reverted_empty"] += 1
            else:
                try:
                    _blogger_request(session, "POST", f"/blogs/{BLOG_ID}/posts/{pid}/revert")
                    reverted_ids.add(pid)
                    summary["reverted_empty"] += 1
                    time.sleep(0.15)
                except Exception as e:
                    summary["actions"].append(f"Failed to revert 0w post {pid}: {e}")

        for p in posts:
            pid = p["id"]
            if pid in reverted_ids:
                continue
            title = (p.get("title") or "").strip()
            purl = (p.get("url") or "").strip()
            if pid in EXACT_DUPLICATE_POST_IDS:
                if dry_run:
                    if purl:
                        empty_urls.add(purl)
                    summary["actions"].append(f"[DRY RUN] Would revert duplicate post: {title} ({purl})")
                    reverted_ids.add(pid)
                    summary["reverted_duplicates"] += 1
                else:
                    try:
                        _blogger_request(session, "POST", f"/blogs/{BLOG_ID}/posts/{pid}/revert")
                        if purl:
                            empty_urls.add(purl)
                        reverted_ids.add(pid)
                        summary["reverted_duplicates"] += 1
                        time.sleep(0.15)
                    except Exception as e:
                        summary["actions"].append(f"Failed to revert duplicate {pid}: {e}")
            elif is_off_topic_candidate(title, purl):
                if dry_run:
                    if purl:
                        empty_urls.add(purl)
                    summary["actions"].append(f"[DRY RUN] Would revert off-topic post: {title}")
                    reverted_ids.add(pid)
                    summary["reverted_offtopic"] += 1
                else:
                    try:
                        _blogger_request(session, "POST", f"/blogs/{BLOG_ID}/posts/{pid}/revert")
                        if purl:
                            empty_urls.add(purl)
                        reverted_ids.add(pid)
                        summary["reverted_offtopic"] += 1
                        time.sleep(0.15)
                    except Exception as e:
                        summary["actions"].append(f"Failed to revert off-topic {pid}: {e}")

        # Fix raw-markdown duplicate trust pages (/p/about-aitoolnotes.html, /p/contact-aitoolnotes.html)
        try:
            pages = _blogger_request(
                session, "GET", f"/blogs/{BLOG_ID}/pages",
                params={"status": "LIVE", "fetchBodies": "true"},
            ).get("items", [])
            for pg in pages:
                pg_title = (pg.get("title") or "").strip()
                pg_content = pg.get("content", "") or ""
                if pg_title in ("About AIToolNotes", "Contact AIToolNotes") and pg_content.lstrip().startswith("# "):
                    if dry_run:
                        summary["actions"].append(f"[DRY RUN] Would revert duplicate raw-markdown page: {pg_title}")
                    else:
                        _blogger_request(session, "POST", f"/blogs/{BLOG_ID}/pages/{pg['id']}/revert")
                    summary["repaired_pages"] += 1
        except Exception as e:
            summary["actions"].append(f"Static page check skipped: {e}")

    # 2. Repair links, headings, labels, and cluster internal links on remaining live posts
    live_nonempty_posts = [
        p for p in posts
        if p["id"] not in reverted_ids and (p.get("url") or "").strip() not in empty_urls
    ]
    url_remap = build_url_remap_lookup(posts + drafts, empty_urls)

    for p in live_nonempty_posts:
        pid = p["id"]
        title = (p.get("title") or "").strip()
        raw = p.get("content", "") or ""
        labels = p.get("labels") or []

        new_html, new_labels, notes = repair_post_html_and_links(
            raw_html=raw,
            title=title,
            post_url=(p.get("url") or "").strip(),
            labels=labels,
            live_nonempty_posts=live_nonempty_posts,
            dead_urls=empty_urls,
            url_remap=url_remap,
        )
        if not notes:
            continue

        if dry_run:
            summary["actions"].append(f"[DRY RUN] Would update '{title}': {', '.join(notes)}")
            summary["updated_posts"] += 1
        else:
            body = {
                "kind": "blogger#post",
                "id": pid,
                "title": title,
                "content": new_html,
                "labels": new_labels,
            }
            try:
                _blogger_request(session, "PATCH", f"/blogs/{BLOG_ID}/posts/{pid}", json=body)
                summary["updated_posts"] += 1
                summary["actions"].append(f"Updated '{title}': {', '.join(notes)}")
                time.sleep(0.2)
            except Exception as e:
                summary["actions"].append(f"Failed to update '{title}' ({pid}): {e}")

    return summary


# ---------------------------------------------------------------------------
# DAILY KPI RECORD & CHANGELOG
# ---------------------------------------------------------------------------

def save_daily_seo_record(
    audit: dict,
    tech: dict,
    analytics: dict,
    opportunities: list[dict],
    repairs: dict | None = None,
) -> None:
    """Append daily SEO metrics snapshot and human-readable markdown record."""
    os.makedirs(REPORTS_DIR, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    today = now_iso[:10]

    snapshot = {
        "date": today,
        "timestamp": now_iso,
        "live_posts": audit["total_live"],
        "empty_posts": audit["empty_count"],
        "nonempty_posts": audit["nonempty_count"],
        "avg_words": audit["avg_words"],
        "zero_internal_links": audit["zero_internal_count"],
        "unlabeled_posts": audit["unlabeled_count"],
        "broken_404_links": audit["broken_404_links_count"],
        "links_to_empty": audit["links_to_empty_count"],
        "duplicate_clusters": audit["duplicate_clusters_count"],
        "cluster_distribution": audit["cluster_distribution"],
        "ga4_installed": tech.get("ga4_installed", False),
        "gsc_clicks": analytics["gsc_totals"]["clicks"],
        "gsc_impressions": analytics["gsc_totals"]["impressions"],
        "keyword_opportunities_found": len(opportunities),
        "repairs": repairs or {},
    }

    history: list[dict] = []
    if os.path.exists(METRICS_HISTORY_FILE):
        try:
            with open(METRICS_HISTORY_FILE, "r", encoding="utf-8") as f:
                history = json.load(f)
        except Exception:
            history = []
    history.append(snapshot)
    history = history[-180:]
    with open(METRICS_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)

    with open(OPPORTUNITIES_FILE, "w", encoding="utf-8") as f:
        json.dump(opportunities, f, indent=2, ensure_ascii=False)

    entry_lines = [
        f"## {today} ({now_iso})",
        f"- **Live Posts:** {audit['total_live']} (Non-empty: {audit['nonempty_count']}, Empty 0w: {audit['empty_count']})",
        f"- **Avg Word Count (non-empty):** {audit['avg_words']}",
        f"- **Broken 404 Links:** {audit['broken_404_links_count']} | **Links to Empty Posts:** {audit['links_to_empty_count']}",
        f"- **Posts Missing Internal Links:** {audit['zero_internal_count']} | **Unlabeled:** {audit['unlabeled_count']}",
        f"- **Duplicate Topic Clusters:** {audit['duplicate_clusters_count']}",
        f"- **Cluster Distribution:** {json.dumps(audit['cluster_distribution'])}",
        f"- **GSC ({analytics['gsc_source']}):** {analytics['gsc_totals']['clicks']} clicks / {analytics['gsc_totals']['impressions']} impressions",
        f"- **GA4 Installed:** {tech.get('ga4_installed')} | **Monetag Bloat:** {tech.get('monetag_script_detected')}",
        f"- **Keyword Gaps Discovered:** {len(opportunities)}",
    ]
    if repairs:
        entry_lines.append(
            f"- **Repairs Executed:** reverted_empty={repairs.get('reverted_empty', 0)}, "
            f"reverted_dups={repairs.get('reverted_duplicates', 0)}, "
            f"updated_posts={repairs.get('updated_posts', 0)}, "
            f"repaired_pages={repairs.get('repaired_pages', 0)}"
        )
    if tech.get("issues"):
        entry_lines.append("- **Open Technical Issues:** " + " | ".join(tech["issues"]))
    entry_lines.append("")

    header = "# AIToolNotes Daily SEO Audit & Growth Log\n\n"
    existing = ""
    if os.path.exists(DAILY_LOG_FILE):
        with open(DAILY_LOG_FILE, "r", encoding="utf-8") as f:
            existing = f.read()
        if existing.startswith("# AIToolNotes"):
            existing = existing.split("\n\n", 1)[-1]
    with open(DAILY_LOG_FILE, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(entry_lines) + "\n" + existing)


def run_audit_cycle(
    repair_live: bool = False,
    repair_links_only: bool = False,
    dry_run: bool = False,
    enable_network_keywords: bool = True,
) -> dict:
    """Run full audit -> analytics -> keyword gap discovery -> optional repair -> daily record."""
    repairs = None
    if repair_live or repair_links_only:
        repairs = repair_live_site(dry_run=dry_run, repair_links_only=repair_links_only)
        print("Live repair summary:", json.dumps({k: v for k, v in repairs.items() if k != "actions"}, indent=2))

    # Fetch fresh post state after repairs (fallback to public feed if no OAuth)
    try:
        session = get_blogger_session()
        posts = fetch_all_blogger_posts(session, BLOG_ID, status="LIVE")
    except Exception:
        posts = fetch_public_posts_feed(BLOG_URL)

    audit = audit_posts_dataset(posts)
    sample_url = next((p["url"] for p in posts if p.get("url") and len((p.get("content") or "")) > 500), None)
    tech = audit_live_html_technical(sample_url)
    analytics = load_gsc_and_ga4_metrics()

    existing_for_kw = [
        {"title": p.get("title", ""), "primary_keyword": ""}
        for p in posts
        if len(BeautifulSoup(p.get("content", "") or "", "html.parser").get_text(" ", strip=True).split()) > 0
    ]
    opportunities = discover_low_competition_keywords(
        existing_for_kw,
        enable_network=enable_network_keywords,
        max_results=25,
    )

    try:
        live_sm_urls = fetch_live_sitemap_urls()
        if live_sm_urls:
            sync_local_sitemap_snapshot(live_sm_urls)
    except Exception as sm_err:
        print(f"Sitemap snapshot sync skipped: {sm_err}")

    save_daily_seo_record(audit, tech, analytics, opportunities, repairs=repairs)

    print(
        f"\nSEO Audit Complete: live={audit['total_live']} (nonempty={audit['nonempty_count']}, "
        f"empty={audit['empty_count']}), broken_404={audit['broken_404_links_count']}, "
        f"links_to_empty={audit['links_to_empty_count']}, zero_internal={audit['zero_internal_count']}, "
        f"keyword_gaps={len(opportunities)}"
    )
    return {
        "audit": audit,
        "tech": tech,
        "analytics": analytics,
        "opportunities_count": len(opportunities),
        "repairs": repairs,
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="AIToolNotes Organic Search Growth Engine")
    parser.add_argument("--daily-audit", action="store_true", help="Run full audit, keyword research & log metrics.")
    parser.add_argument("--repair-live", action="store_true", help="Revert empty/duplicate posts and fix links/labels/clusters.")
    parser.add_argument("--repair-links", action="store_true", help="Only repair links, labels, and cluster links on live posts.")
    parser.add_argument("--dry-run", action="store_true", help="Preview live Blogger edits without modifying anything.")
    parser.add_argument("--no-network-kw", action="store_true", help="Skip live Google Suggest keyword calls.")
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args()
    run_audit_cycle(
        repair_live=args.repair_live,
        repair_links_only=args.repair_links,
        dry_run=args.dry_run,
        enable_network_keywords=not args.no_network_kw,
    )
