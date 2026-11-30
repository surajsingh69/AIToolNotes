"""Social traffic syndication for AIToolNotes.

Auto-generates platform-optimized social media snippets after each post
and optionally posts them via free APIs (Reddit, Dev.to, Hashnode, HackerNews).

This module generates content files that can be:
1. Auto-posted via APIs (Reddit, Dev.to, Hashnode with tokens)
2. Saved as ready-to-post drafts for manual sharing
3. Used by GitHub Actions to create issues with copy-paste snippets

Required secrets (all optional — graceful degradation):
  REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET, REDDIT_USERNAME, REDDIT_PASSWORD
  DEVTO_API_KEY
  HASHNODE_TOKEN, HASHNODE_PUBLICATION_ID
  MEDIUM_TOKEN
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests


BLOG_URL = "https://aitoolnotes.blogspot.com"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; AIToolNotes/1.0; "
        "+https://aitoolnotes.blogspot.com)"
    )
}


# ---------------------------------------------------------------------------
# SNIPPET GENERATORS
# ---------------------------------------------------------------------------

def generate_twitter_snippet(title: str, url: str, keywords: list[str] | None = None) -> str:
    """Generate a tweet-sized snippet with hashtags."""
    hashtags = []
    if keywords:
        for kw in keywords[:3]:
            tag = re.sub(r"[^a-zA-Z0-9]", "", kw.title())
            if tag and len(tag) <= 20:
                hashtags.append(f"#{tag}")

    base_tags = "#AITools #AI #Tech"
    extra = " ".join(hashtags[:2]) if hashtags else ""
    tags = f"{extra} {base_tags}".strip()

    # Twitter limit is 280 chars
    max_title_len = 280 - len(url) - len(tags) - 10
    short_title = title[:max_title_len] if len(title) > max_title_len else title

    return f"🤖 {short_title}\n\n{url}\n\n{tags}"


def generate_reddit_snippet(
    title: str,
    url: str,
    summary: str = "",
    subreddit: str = "artificial",
) -> dict:
    """Generate a Reddit post dict."""
    body = (
        f"{summary}\n\n"
        f"Full guide: {url}\n\n"
        f"---\n"
        f"*From [AIToolNotes]({BLOG_URL}) — free AI tool reviews and tutorials.*"
    ) if summary else f"Full guide: {url}"

    return {
        "subreddit": subreddit,
        "title": title[:300],
        "body": body,
        "url": url,
    }


def generate_devto_article(
    title: str,
    url: str,
    summary: str = "",
    keywords: list[str] | None = None,
) -> dict:
    """Generate a Dev.to cross-post article body."""
    tags = []
    if keywords:
        for kw in keywords[:4]:
            tag = re.sub(r"[^a-z0-9]", "", kw.lower())
            if tag and len(tag) <= 20:
                tags.append(tag)
    if "ai" not in tags:
        tags.insert(0, "ai")
    tags = tags[:4]

    body = (
        f"{summary}\n\n"
        f"👉 **[Read the full guide on AIToolNotes]({url})**\n\n"
        f"---\n\n"
        f"*Originally published at [AIToolNotes]({BLOG_URL})*"
    )

    return {
        "title": title,
        "body_markdown": body,
        "tags": tags,
        "canonical_url": url,
        "published": True,
    }


def generate_hackernews_submission(title: str, url: str) -> dict:
    """Generate a Hacker News 'Show HN' or link submission."""
    # Only prefix with "Show HN:" if it's a tool/project launch
    hn_title = title[:80]
    return {
        "title": hn_title,
        "url": url,
    }


def generate_linkedin_snippet(title: str, url: str, summary: str = "") -> str:
    """Generate a LinkedIn post."""
    return (
        f"🤖 {title}\n\n"
        f"{summary}\n\n"
        f"👉 Read the full guide: {url}\n\n"
        f"#AITools #ArtificialIntelligence #Productivity #Tech"
    )


# ---------------------------------------------------------------------------
# API POSTING (optional — only if secrets are configured)
# ---------------------------------------------------------------------------

def post_to_devto(article: dict) -> str | None:
    """Cross-post to Dev.to. Returns the Dev.to URL or None."""
    api_key = os.getenv("DEVTO_API_KEY", "").strip()
    if not api_key:
        return None

    try:
        resp = requests.post(
            "https://dev.to/api/articles",
            json={"article": article},
            headers={
                "api-key": api_key,
                "Content-Type": "application/json",
                **HEADERS,
            },
            timeout=30,
        )
        if resp.status_code in (200, 201):
            data = resp.json()
            devto_url = data.get("url", "")
            print(f"  [Dev.to] Published: {devto_url}")
            return devto_url
        else:
            print(f"  [Dev.to] HTTP {resp.status_code}: {resp.text[:200]}")
            return None
    except Exception as e:
        print(f"  [Dev.to] Failed: {e}")
        return None


def post_to_hashnode(
    title: str,
    content_markdown: str,
    canonical_url: str,
    tags: list[str] | None = None,
) -> str | None:
    """Cross-post to Hashnode. Returns the Hashnode URL or None."""
    token = os.getenv("HASHNODE_TOKEN", "").strip()
    pub_id = os.getenv("HASHNODE_PUBLICATION_ID", "").strip()
    if not token or not pub_id:
        return None

    # Hashnode uses GraphQL
    mutation = """
    mutation PublishPost($input: PublishPostInput!) {
        publishPost(input: $input) {
            post {
                url
            }
        }
    }
    """

    tag_objects = [{"slug": t.lower(), "name": t} for t in (tags or ["ai"])[:5]]

    variables = {
        "input": {
            "title": title,
            "contentMarkdown": content_markdown,
            "publicationId": pub_id,
            "tags": tag_objects,
            "originalArticleURL": canonical_url,
            "disableComments": False,
        }
    }

    try:
        resp = requests.post(
            "https://gql.hashnode.com",
            json={"query": mutation, "variables": variables},
            headers={
                "Authorization": token,
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        data = resp.json()
        post_data = (data.get("data") or {}).get("publishPost", {}).get("post", {})
        hashnode_url = post_data.get("url", "")
        if hashnode_url:
            print(f"  [Hashnode] Published: {hashnode_url}")
            return hashnode_url
        else:
            print(f"  [Hashnode] No URL in response: {data}")
            return None
    except Exception as e:
        print(f"  [Hashnode] Failed: {e}")
        return None


# ---------------------------------------------------------------------------
# MASTER SYNDICATION FUNCTION
# ---------------------------------------------------------------------------

def syndicate_post(
    title: str,
    post_url: str,
    summary: str = "",
    keywords: list[str] | None = None,
    article_html: str = "",
) -> dict:
    """Generate and optionally post social snippets for a new blog post.

    Returns a dict of generated snippets and posting results.
    """
    results = {
        "post_url": post_url,
        "title": title,
        "snippets": {},
        "posted_to": [],
    }

    print(f"\n  Syndicating: {title}")

    # Generate snippets for all platforms
    results["snippets"]["twitter"] = generate_twitter_snippet(title, post_url, keywords)
    results["snippets"]["linkedin"] = generate_linkedin_snippet(title, post_url, summary)
    results["snippets"]["hackernews"] = generate_hackernews_submission(title, post_url)

    # Dev.to cross-post
    devto_article = generate_devto_article(title, post_url, summary, keywords)
    results["snippets"]["devto"] = devto_article

    devto_url = post_to_devto(devto_article)
    if devto_url:
        results["posted_to"].append({"platform": "devto", "url": devto_url})

    # Hashnode cross-post
    if article_html:
        # Convert HTML to basic markdown for Hashnode
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(article_html, "html.parser")
        md_content = soup.get_text(separator="\n\n")
        md_content = f"# {title}\n\n{md_content}\n\n---\n*Originally published at [AIToolNotes]({post_url})*"
    else:
        md_content = f"# {title}\n\n{summary}\n\n👉 [Read full guide]({post_url})"

    hashnode_url = post_to_hashnode(title, md_content, post_url, keywords)
    if hashnode_url:
        results["posted_to"].append({"platform": "hashnode", "url": hashnode_url})

    # Reddit (generate snippet but don't auto-post — too risky for bans)
    ai_subreddits = [
        "artificial", "MachineLearning", "ChatGPT",
        "OpenAI", "ProductivityApps",
    ]
    results["snippets"]["reddit"] = [
        generate_reddit_snippet(title, post_url, summary, sub)
        for sub in ai_subreddits[:2]
    ]

    posted_count = len(results["posted_to"])
    snippet_count = len(results["snippets"])
    print(f"  Generated {snippet_count} snippets, auto-posted to {posted_count} platform(s)")

    return results


def save_syndication_log(all_results: list[dict], log_dir: str | None = None):
    """Save syndication results to a JSON log for reference."""
    if not all_results:
        return

    log_dir = log_dir or os.path.join(BASE_DIR, "syndication_logs")
    os.makedirs(log_dir, exist_ok=True)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log_path = os.path.join(log_dir, f"syndication_{today}.json")

    existing = []
    if os.path.exists(log_path):
        try:
            with open(log_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            pass

    existing.extend(all_results)

    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2, ensure_ascii=False)

    print(f"  [Syndication] Log saved: {log_path}")
