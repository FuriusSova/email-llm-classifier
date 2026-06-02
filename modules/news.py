from __future__ import annotations

from pathlib import Path
from datetime import datetime, timezone
import json
import logging

try:
    import requests
except Exception: 
    requests = None

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = BASE_DIR / "news_headlines.json"
logger = logging.getLogger("modules.news")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def fetch_headlines_newsapi(api_key: str | None, page_size: int = 50) -> list[dict]:
    if not api_key:
        return []
    url = "https://newsapi.org/v2/top-headlines"
    params = {"category": "business", "language": "en", "pageSize": page_size}
    headers = {"X-Api-Key": api_key}
    try:
        if requests is None:
            raise RuntimeError("requests not available")
        r = requests.get(url, params=params, headers=headers, timeout=10)
        r.raise_for_status()
        data = r.json()
        articles = data.get("articles", [])
        results = []
        for a in articles:
            results.append({
                "title": a.get("title") or "",
                "url": a.get("url") or "",
                "source": (a.get("source") or {}).get("name") or "",
                "publishedAt": a.get("publishedAt") or None,
            })
        return results
    except Exception as exc:
        logger.exception("NewsAPI fetch failed")
        return []


def write_headlines(headlines: list[dict], output_path: Path | None = None) -> Path:
    output = Path(output_path or DEFAULT_OUTPUT)
    payload = {"updated_at": _now_iso(), "headlines": headlines}
    try:
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        logger.exception("Failed to write headlines to %s", output)
    return output


def fetch_and_save_headlines(api_key: str | None = None, output_path: Path | None = None) -> Path:
    """Fetch headlines (using NewsAPI if key provided) and save to JSON. Returns path."""
    logger.info("Fetching headlines (NewsAPI key provided: %s)", bool(api_key))
    headlines = fetch_headlines_newsapi(api_key)
    if not headlines:
        logger.warning("No headlines fetched; writing empty list")
    return write_headlines(headlines, output_path)


if __name__ == "__main__":
    # quick sanity run
    fetch_and_save_headlines(None)
