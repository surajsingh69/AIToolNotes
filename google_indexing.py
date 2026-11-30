"""Google Indexing API + search engine ping module for AIToolNotes.

After each post is published to Blogger, this module:
1. Pings the Google Indexing API (if service account credentials are available)
2. Pings Google, Bing, and IndexNow for immediate crawling
3. Updates the sitemap.xml in the repo with new URLs
4. Pings sitemap URLs to all major search engines

This runs fully automated in GitHub Actions with zero manual intervention.

Required secrets (optional but strongly recommended):
  GOOGLE_INDEXING_SA_JSON  - Google Indexing API service account JSON
  INDEXNOW_KEY             - IndexNow API key (get free at https://www.indexnow.org/)
  BING_API_KEY             - Bing Webmaster API key (optional)

If secrets are missing, the module gracefully degrades to basic HTTP pings.
"""

from __future__ import annotations

import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

import requests

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

BLOG_URL = "https://aitoolnotes.blogspot.com"
SITEMAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sitemap.xml")

INDEXNOW_KEY = os.getenv("INDEXNOW_KEY", "").strip()
BING_API_KEY = os.getenv("BING_API_KEY", "").strip()

# Google Indexing API service account JSON (entire JSON as env var)
GOOGLE_INDEXING_SA_JSON = os.getenv("GOOGLE_INDEXING_SA_JSON", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; AIToolNotes/1.0; "
        "+https://aitoolnotes.blogspot.com)"
    )
}

PING_TIMEOUT = 15


# ---------------------------------------------------------------------------
# GOOGLE INDEXING API (via service account)
# ---------------------------------------------------------------------------

def _get_google_indexing_credentials():
    """Build Google Indexing API credentials from service account JSON."""
    if not GOOGLE_INDEXING_SA_JSON:
        return None

    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build as google_build

        sa_info = json.loads(GOOGLE_INDEXING_SA_JSON)
        creds = service_account.Credentials.from_service_account_info(
            sa_info,
            scopes=["https://www.googleapis.com/auth/indexing"],
        )
        service = google_build("indexing", "v3", credentials=creds)
        return service
    except Exception as e:
        print(f"  [Indexing API] Failed to init: {e}")
        return None


def submit_url_to_google_indexing(url: str, action: str = "URL_UPDATED") -> bool:
    """Submit a URL to Google Indexing API for immediate crawling.

    Args:
        url: The full URL to submit.
        action: 'URL_UPDATED' (new/changed) or 'URL_DELETED'.

    Returns:
        True if successful, False otherwise.
    """
    service = _get_google_indexing_credentials()
    if not service:
        return False

    try:
        body = {"url": url, "type": action}
        result = service.urlNotifications().publish(body=body).execute()
        notify_time = result.get("urlNotificationMetadata", {}).get(
            "latestUpdate", {}
        ).get("notifyTime", "unknown")
        print(f"  [Google Indexing API] Submitted {url} → {notify_time}")
        return True
    except Exception as e:
        print(f"  [Google Indexing API] Failed for {url}: {e}")
        return False


def batch_submit_google_indexing(urls: list[str]) -> int:
    """Submit multiple URLs to Google Indexing API. Returns count of successes."""
    if not GOOGLE_INDEXING_SA_JSON:
        print("  [Google Indexing API] No service account configured, skipping.")
        return 0

    success = 0
    for url in urls:
        if submit_url_to_google_indexing(url):
            success += 1
        time.sleep(0.5)  # Rate limit: 200 requests/day

    return success


# ---------------------------------------------------------------------------
# INDEXNOW (Bing, Yandex, Seznam, Naver — instant indexing)
# ---------------------------------------------------------------------------

def submit_indexnow(urls: list[str]) -> bool:
    """Submit URLs to IndexNow for instant indexing on Bing, Yandex, Seznam, Naver.

    IndexNow is free and covers multiple search engines with one API call.
    Get a key at https://www.indexnow.org/
    """
    key = INDEXNOW_KEY
    if not key:
        print("  [IndexNow] No INDEXNOW_KEY configured, skipping.")
        return False

    if not urls:
        return True

    # IndexNow accepts batch submissions
    payload = {
        "host": urlparse(BLOG_URL).netloc,
        "key": key,
        "keyLocation": f"{BLOG_URL}/{key}.txt",
        "urlList": urls[:10000],  # Max 10K per request
    }

    # Submit to multiple IndexNow endpoints for broader coverage
    endpoints = [
        "https://api.indexnow.org/indexnow",
        "https://www.bing.com/indexnow",
        "https://yandex.com/indexnow",
    ]

    any_success = False
    for endpoint in endpoints:
        try:
            resp = requests.post(
                endpoint,
                json=payload,
                headers={**HEADERS, "Content-Type": "application/json"},
                timeout=PING_TIMEOUT,
            )
            if resp.status_code in (200, 202):
                print(f"  [IndexNow] {endpoint} accepted {len(urls)} URL(s)")
                any_success = True
            else:
                print(f"  [IndexNow] {endpoint} returned {resp.status_code}")
        except Exception as e:
            print(f"  [IndexNow] {endpoint} failed: {e}")

    return any_success


# ---------------------------------------------------------------------------
# CLASSIC SEARCH ENGINE PINGS (HTTP GET-based, no key needed)
# ---------------------------------------------------------------------------

def ping_search_engines(sitemap_url: str | None = None, page_url: str | None = None):
    """Ping major search engines to crawl the sitemap or a specific page.

    Uses the classic HTTP GET ping endpoints that Google, Bing, etc. support.
    No API keys required.
    """
    pings = []

    if sitemap_url:
        encoded_sitemap = quote(sitemap_url, safe="")
        pings.extend([
            (
                "Google Sitemap Ping",
                f"https://www.google.com/ping?sitemap={encoded_sitemap}",
            ),
            (
                "Bing Sitemap Ping",
                f"https://www.bing.com/ping?sitemap={encoded_sitemap}",
            ),
        ])

    if page_url:
        encoded_page = quote(page_url, safe="")
        pings.extend([
            (
                "Google URL Ping",
                f"https://www.google.com/ping?sitemap={encoded_page}",
            ),
        ])

    for name, url in pings:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=PING_TIMEOUT)
            status = "OK" if resp.status_code == 200 else f"HTTP {resp.status_code}"
            print(f"  [{name}] {status}")
        except Exception as e:
            print(f"  [{name}] Failed: {e}")


# ---------------------------------------------------------------------------
# BING WEBMASTER URL SUBMISSION (up to 100/day free)
# ---------------------------------------------------------------------------

def submit_to_bing_webmaster(urls: list[str]) -> bool:
    """Submit URLs to Bing Webmaster API for fast crawling."""
    if not BING_API_KEY:
        print("  [Bing Webmaster] No BING_API_KEY configured, skipping.")
        return False

    site_url = quote(BLOG_URL, safe="")
    endpoint = (
        f"https://ssl.bing.com/webmaster/api.svc/json/"
        f"SubmitUrlbatch?apikey={BING_API_KEY}"
    )

    payload = {
        "siteUrl": BLOG_URL,
        "urlList": urls[:100],  # Max 100/day
    }

    try:
        resp = requests.post(
            endpoint,
            json=payload,
            headers={**HEADERS, "Content-Type": "application/json"},
            timeout=PING_TIMEOUT,
        )
        if resp.status_code == 200:
            print(f"  [Bing Webmaster] Submitted {len(urls)} URL(s)")
            return True
        else:
            print(f"  [Bing Webmaster] HTTP {resp.status_code}: {resp.text[:200]}")
            return False
    except Exception as e:
        print(f"  [Bing Webmaster] Failed: {e}")
        return False


# ---------------------------------------------------------------------------
# SITEMAP MANAGEMENT
# ---------------------------------------------------------------------------

NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
ET.register_namespace("", NS)


def load_sitemap_urls(sitemap_path: str = SITEMAP_PATH) -> set[str]:
    """Load existing URLs from sitemap.xml."""
    urls = set()
    if not os.path.exists(sitemap_path):
        return urls

    try:
        tree = ET.parse(sitemap_path)
        root = tree.getroot()
        for url_elem in root.findall(f"{{{NS}}}url"):
            loc = url_elem.find(f"{{{NS}}}loc")
            if loc is not None and loc.text:
                urls.add(loc.text.strip())
    except Exception as e:
        print(f"  [Sitemap] Failed to parse {sitemap_path}: {e}")

    return urls


def add_urls_to_sitemap(
    new_urls: list[str],
    sitemap_path: str = SITEMAP_PATH,
    priority: str = "0.8",
) -> list[str]:
    """Add new URLs to sitemap.xml. Returns list of actually added URLs."""
    if not new_urls:
        return []

    existing = load_sitemap_urls(sitemap_path)
    to_add = [u for u in new_urls if u not in existing]

    if not to_add:
        print(f"  [Sitemap] All {len(new_urls)} URL(s) already in sitemap.")
        return []

    # Parse or create sitemap
    if os.path.exists(sitemap_path):
        tree = ET.parse(sitemap_path)
        root = tree.getroot()
    else:
        root = ET.Element(f"{{{NS}}}urlset")
        tree = ET.ElementTree(root)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for url in to_add:
        url_elem = ET.SubElement(root, f"{{{NS}}}url")
        loc = ET.SubElement(url_elem, f"{{{NS}}}loc")
        loc.text = url
        lastmod = ET.SubElement(url_elem, f"{{{NS}}}lastmod")
        lastmod.text = today
        changefreq = ET.SubElement(url_elem, f"{{{NS}}}changefreq")
        changefreq.text = "weekly"
        prio = ET.SubElement(url_elem, f"{{{NS}}}priority")
        prio.text = priority

    # Write with XML declaration
    ET.indent(tree, space="  ")
    tree.write(sitemap_path, encoding="UTF-8", xml_declaration=True)

    print(f"  [Sitemap] Added {len(to_add)} new URL(s) (total: {len(existing) + len(to_add)})")
    return to_add


# ---------------------------------------------------------------------------
# MASTER INDEXING FUNCTION (called after each post)
# ---------------------------------------------------------------------------

def notify_search_engines(
    post_url: str,
    all_new_urls: list[str] | None = None,
) -> dict:
    """Notify all search engines about a newly published post.

    Call this after each `post_to_blogger()` call with the new post URL.
    Optionally pass `all_new_urls` to batch-submit at end of run.

    Returns a summary dict of what succeeded.
    """
    results = {
        "url": post_url,
        "google_indexing_api": False,
        "indexnow": False,
        "bing_webmaster": False,
        "sitemap_updated": False,
        "classic_pings": True,
    }

    urls_to_submit = all_new_urls or [post_url]

    print(f"\n  Notifying search engines about: {post_url}")

    # 1. Google Indexing API (fastest for Google)
    results["google_indexing_api"] = submit_url_to_google_indexing(post_url)

    # 2. IndexNow (Bing, Yandex, Seznam, Naver)
    results["indexnow"] = submit_indexnow(urls_to_submit)

    # 3. Bing Webmaster API
    results["bing_webmaster"] = submit_to_bing_webmaster(urls_to_submit)

    # 4. Update sitemap.xml
    added = add_urls_to_sitemap(urls_to_submit)
    results["sitemap_updated"] = len(added) > 0

    # 5. Classic HTTP pings (always works, no keys needed)
    sitemap_url = f"{BLOG_URL}/sitemap.xml"
    ping_search_engines(sitemap_url=sitemap_url, page_url=post_url)

    return results


def notify_all_existing_posts() -> dict:
    """Submit ALL existing blog posts for indexing (run once to fix 'no views').

    Reads sitemap.xml and submits every URL to Google Indexing API + IndexNow.
    Use as a one-time catch-up for posts that were never indexed.
    """
    urls = sorted(load_sitemap_urls())
    if not urls:
        print("  [Bulk Index] No URLs found in sitemap.xml")
        return {"total": 0, "google": 0, "indexnow": False}

    print(f"\n  [Bulk Index] Submitting {len(urls)} URLs for indexing...")

    # Google Indexing API (200/day limit)
    google_success = batch_submit_google_indexing(urls[:200])

    # IndexNow (batch submit all)
    indexnow_ok = submit_indexnow(urls)

    # Bing Webmaster (100/day limit)
    submit_to_bing_webmaster(urls[:100])

    # Classic pings
    ping_search_engines(sitemap_url=f"{BLOG_URL}/sitemap.xml")

    return {
        "total": len(urls),
        "google": google_success,
        "indexnow": indexnow_ok,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="AIToolNotes Google Indexing & Search Engine Notification"
    )
    parser.add_argument(
        "--bulk-index",
        action="store_true",
        help="Submit ALL sitemap URLs for indexing (one-time catch-up)",
    )
    parser.add_argument(
        "--url",
        type=str,
        help="Submit a single URL for indexing",
    )
    parser.add_argument(
        "--ping-sitemap",
        action="store_true",
        help="Ping search engines about the sitemap",
    )
    args = parser.parse_args()

    if args.bulk_index:
        result = notify_all_existing_posts()
        print(f"\nBulk indexing complete: {result}")
    elif args.url:
        result = notify_search_engines(args.url)
        print(f"\nIndexing result: {result}")
    elif args.ping_sitemap:
        ping_search_engines(sitemap_url=f"{BLOG_URL}/sitemap.xml")
    else:
        parser.print_help()
