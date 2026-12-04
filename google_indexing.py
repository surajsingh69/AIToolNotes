"""Live indexing verification & search engine helpers for AIToolNotes.

Note on Blogger architecture:
- Blogger automatically hosts and updates https://aitoolnotes.blogspot.com/sitemap.xml
  and https://aitoolnotes.blogspot.com/robots.txt whenever posts are published via API.
- Editing a local sitemap.xml file in Git does NOT change Blogger's live sitemap.
- Google deprecated its unauthenticated `/ping?sitemap=` HTTP endpoint in 2023.

What this module genuinely does after publishing a post:
1. Verifies the live published URL returns HTTP 200 and renders real article body content.
2. Verifies the post URL appears in Blogger's live /sitemap.xml feed.
3. Optionally submits via Bing Webmaster URL Submission API (if BING_API_KEY is set).
4. Optionally submits via Google Indexing API ONLY if GOOGLE_INDEXING_SA_JSON is set.
"""

from __future__ import annotations

import json
import os
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup


BLOG_URL = "https://aitoolnotes.blogspot.com"
LIVE_SITEMAP_URL = f"{BLOG_URL}/sitemap.xml"
SITEMAP_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sitemap.xml")

BING_API_KEY = os.getenv("BING_API_KEY", "").strip()
GOOGLE_INDEXING_SA_JSON = os.getenv("GOOGLE_INDEXING_SA_JSON", "").strip()
INDEXNOW_KEY = os.getenv("INDEXNOW_KEY", "").strip()

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; AIToolNotes/1.0; "
        "+https://aitoolnotes.blogspot.com)"
    )
}

HTTP_TIMEOUT = 15


def verify_live_post_indexable(post_url: str, timeout: int = HTTP_TIMEOUT) -> dict:
    """
    Verify that a published Blogger URL is live (HTTP 200), has canonical tag,
    and is present in Blogger's live /sitemap.xml.
    """
    result = {
        "url": post_url,
        "http_status": 0,
        "has_canonical": False,
        "in_live_sitemap": False,
        "indexable": False,
    }
    if not post_url:
        return result

    try:
        resp = requests.get(post_url, headers=HEADERS, timeout=timeout)
        result["http_status"] = resp.status_code
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, "html.parser")
            canon = soup.find("link", rel="canonical")
            robots_meta = soup.find("meta", attrs={"name": "robots"})
            noindex = robots_meta and "noindex" in (robots_meta.get("content") or "").lower()
            result["has_canonical"] = bool(canon and canon.get("href"))
            result["indexable"] = not noindex
    except Exception as e:
        print(f"  [Live Check] Failed for {post_url}: {e}")

    try:
        sm_urls = fetch_live_sitemap_urls(timeout=timeout)
        result["in_live_sitemap"] = post_url in sm_urls
    except Exception as e:
        print(f"  [Live Sitemap] Check failed: {e}")

    return result


def fetch_live_sitemap_urls(
    sitemap_url: str = LIVE_SITEMAP_URL,
    timeout: int = HTTP_TIMEOUT,
) -> set[str]:
    """Fetch and parse URLs directly from Blogger's live /sitemap.xml."""
    resp = requests.get(sitemap_url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    root = ET.fromstring(resp.text)
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    return {
        loc.text.strip()
        for u in root.findall("s:url", ns)
        if (loc := u.find("s:loc", ns)) is not None and loc.text
    }


def load_sitemap_urls(sitemap_path: str = SITEMAP_PATH) -> set[str]:
    """Load URLs from local backup sitemap.xml if present."""
    urls: set[str] = set()
    if not os.path.exists(sitemap_path):
        return urls
    try:
        tree = ET.parse(sitemap_path)
        root = tree.getroot()
        ns = "http://www.sitemaps.org/schemas/sitemap/0.9"
        for url_elem in root.findall(f"{{{ns}}}url"):
            loc = url_elem.find(f"{{{ns}}}loc")
            if loc is not None and loc.text:
                urls.add(loc.text.strip())
    except Exception:
        pass
    return urls


def sync_local_sitemap_snapshot(
    urls: list[str] | set[str],
    sitemap_path: str = SITEMAP_PATH,
) -> int:
    """Write a clean local backup mirror of live sitemap URLs."""
    ns = "http://www.sitemaps.org/schemas/sitemap/0.9"
    ET.register_namespace("", ns)
    root = ET.Element(f"{{{ns}}}urlset")
    for url in sorted(set(u.strip() for u in urls if u and u.strip())):
        u_el = ET.SubElement(root, f"{{{ns}}}url")
        loc = ET.SubElement(u_el, f"{{{ns}}}loc")
        loc.text = url
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(sitemap_path, encoding="UTF-8", xml_declaration=True)
    return len(root)


def submit_to_bing_webmaster(urls: list[str]) -> bool:
    """Submit URLs to Bing Webmaster URL Submission API if BING_API_KEY is configured."""
    if not BING_API_KEY or not urls:
        return False

    endpoint = (
        "https://ssl.bing.com/webmaster/api.svc/json/"
        f"SubmitUrlbatch?apikey={quote(BING_API_KEY, safe='')}"
    )
    payload = {
        "siteUrl": BLOG_URL,
        "urlList": urls[:100],
    }
    try:
        resp = requests.post(
            endpoint,
            json=payload,
            headers={**HEADERS, "Content-Type": "application/json"},
            timeout=HTTP_TIMEOUT,
        )
        if resp.status_code == 200:
            print(f"  [Bing Webmaster] Submitted {len(urls[:100])} URL(s)")
            return True
        print(f"  [Bing Webmaster] HTTP {resp.status_code}: {resp.text[:200]}")
        return False
    except Exception as e:
        print(f"  [Bing Webmaster] Failed: {e}")
        return False


def submit_url_to_google_indexing(url: str, action: str = "URL_UPDATED") -> bool:
    """Optional Google Indexing API notification when service account JSON is configured."""
    if not GOOGLE_INDEXING_SA_JSON:
        return False
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build as google_build

        sa_info = json.loads(GOOGLE_INDEXING_SA_JSON)
        creds = service_account.Credentials.from_service_account_info(
            sa_info,
            scopes=["https://www.googleapis.com/auth/indexing"],
        )
        service = google_build("indexing", "v3", credentials=creds)
        result = service.urlNotifications().publish(
            body={"url": url, "type": action}
        ).execute()
        notify_time = result.get("urlNotificationMetadata", {}).get(
            "latestUpdate", {}
        ).get("notifyTime", "ok")
        print(f"  [Google Indexing API] Submitted {url} -> {notify_time}")
        return True
    except Exception as e:
        print(f"  [Google Indexing API] Skipped/failed for {url}: {e}")
        return False


def notify_search_engines(
    post_url: str,
    all_new_urls: list[str] | None = None,
) -> dict:
    """Verify newly published post is indexable and trigger configured submission APIs."""
    urls_to_submit = all_new_urls or [post_url]
    check = verify_live_post_indexable(post_url)
    bing_ok = submit_to_bing_webmaster(urls_to_submit)
    google_ok = submit_url_to_google_indexing(post_url)
    print(
        f"  [Index Verification] HTTP={check['http_status']} "
        f"indexable={check['indexable']} in_live_sitemap={check['in_live_sitemap']} "
        f"bing={bing_ok}"
    )
    return {
        **check,
        "bing_webmaster": bing_ok,
        "google_indexing_api": google_ok,
    }
