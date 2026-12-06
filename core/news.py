"""News presentation data. Publisher URLs and text remain untrusted content."""
from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urlsplit, urlunsplit


def web_url(value) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            return ""
        if parsed.port is not None and parsed.port not in (80, 443):
            return ""
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))[:4096]
    except ValueError:
        return ""


def articles(values) -> list[dict]:
    clean, seen = [], set()
    if not isinstance(values, (list, tuple)):
        return clean
    for value in (values or [])[:12]:
        if not isinstance(value, dict):
            continue
        title = str(value.get("title") or "").strip()[:240]
        url = web_url(value.get("url"))
        if not title or (url or title) in seen:
            continue
        seen.add(url or title)
        clean.append({"title": title, "snippet": str(value.get("snippet") or "")[:1200],
                      "url": url, "source": str(value.get("source") or urlsplit(url).hostname or "")[:100],
                      "image": web_url(value.get("image")), "published": str(value.get("published") or "")[:80]})
    return clean[:8]


def from_text(text: str) -> list[dict]:
    """Recover only numbered headlines and URLs actually present in a result."""
    rows, current = [], None
    for line in str(text or "").splitlines():
        match = re.match(r"^\s*\d+[.)]\s+(.+)", line)
        if match:
            current = {"title": match.group(1).strip(), "snippet": "", "url": ""}
            rows.append(current)
        elif current is not None:
            url = web_url(line.strip().removeprefix("Source: "))
            if not url:
                link = re.search(r"\[[^\]]*\]\((https?://[^\s)]+)\)", line)
                url = web_url(link.group(1)) if link else ""
            if url:
                current["url"] = url
            elif line.strip():
                current["snippet"] += (" " if current["snippet"] else "") + line.strip()
    return articles(rows)


@dataclass
class NewsBundle:
    text: str
    articles: list[dict]
