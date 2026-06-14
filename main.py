from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from markdownify import markdownify as html_to_markdown
from openai import OpenAI
from slugify import slugify


SUPPORT_BASE_URL = "https://support.optisigns.com"
SYSTEM_PROMPT = (
    "You are OptiBot, the customer-support bot for OptiSigns.com.\n"
    "\u2022 Tone: helpful, factual, concise.\n"
    "\u2022 Only answer using the uploaded docs.\n"
    "\u2022 Max 5 bullet points; else link to the doc.\n"
    '\u2022 Cite up to 3 "Article URL:" lines per reply.'
)

CHUNKING_STRATEGY = {
    "type": "static",
    "static": {
        "max_chunk_size_tokens": 800,
        "chunk_overlap_tokens": 200,
    },
}


@dataclass(frozen=True)
class Article:
    id: int
    title: str
    url: str
    slug: str
    updated_at: str
    html: str


def setup_logging() -> None:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logging.warning("Invalid %s=%r; using %s", name, raw, default)
        return default


def article_from_zendesk_item(item: dict[str, Any]) -> Article:
    title = item.get("title") or f"article-{item['id']}"
    article_id = int(item["id"])
    return Article(
        id=article_id,
        title=title,
        url=item.get("html_url") or item.get("url"),
        slug=f"{article_id}-{slugify(title)[:80]}",
        updated_at=item.get("updated_at") or "",
        html=item.get("body") or "",
    )


def configured_seed_queries() -> list[str]:
    raw = os.getenv("SEED_SEARCH_QUERIES", "YouTube")
    return [query.strip() for query in raw.split(",") if query.strip()]


def fetch_articles(locale: str, limit: int) -> list[Article]:
    articles: list[Article] = []
    seen_ids: set[int] = set()
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "optibot-mini-clone/1.0 (+take-home-test)",
            "Accept": "application/json",
        }
    )

    url: str | None = (
        f"{SUPPORT_BASE_URL}/api/v2/help_center/{locale}/articles.json"
        "?per_page=100&sort_by=updated_at&sort_order=desc"
    )

    while url and len(articles) < limit:
        logging.info("Fetching Zendesk articles page: %s", url)
        response = session.get(url, timeout=30)
        response.raise_for_status()
        payload = response.json()

        for item in payload.get("articles", []):
            if len(articles) >= limit:
                break
            article = article_from_zendesk_item(item)
            if article.id in seen_ids:
                continue
            seen_ids.add(article.id)
            articles.append(article)

        url = payload.get("next_page")

    for query in configured_seed_queries():
        logging.info("Fetching Zendesk seed query: %s", query)
        response = session.get(
            f"{SUPPORT_BASE_URL}/api/v2/help_center/articles/search.json",
            params={"query": query, "locale": locale, "per_page": 5},
            timeout=30,
        )
        response.raise_for_status()
        for item in response.json().get("results", []):
            article = article_from_zendesk_item(item)
            if article.id in seen_ids:
                continue
            seen_ids.add(article.id)
            articles.append(article)

    return articles


def clean_html_to_markdown(article: Article) -> str:
    soup = BeautifulSoup(article.html, "html.parser")

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    for tag in soup.find_all(True):
        attrs = dict(tag.attrs)
        for key in attrs:
            if key.startswith("data-") or key in {"class", "style", "id"}:
                del tag.attrs[key]

    for link in soup.find_all("a", href=True):
        href = str(link["href"]).strip()
        parsed = urlparse(href)
        if parsed.netloc == "support.optisigns.com":
            relative = parsed.path
            if parsed.query:
                relative += f"?{parsed.query}"
            if parsed.fragment:
                relative += f"#{parsed.fragment}"
            link["href"] = relative

    markdown = html_to_markdown(
        str(soup),
        heading_style="ATX",
        bullets="-",
        code_language="",
        strip=["img"],
    )
    markdown = normalize_markdown(markdown)

    return (
        f"# {article.title}\n\n"
        f"Article URL: {article.url}\n"
        f"Last Updated: {article.updated_at}\n\n"
        f"{markdown}\n\n"
        f"## Source\n\n"
        f"Article URL: {article.url}\n"
    )


def normalize_markdown(markdown: str) -> str:
    markdown = markdown.replace("\r\n", "\n").replace("\r", "\n")
    markdown = markdown.replace("\u00a0", " ").replace("\u00c2", "")
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    markdown = re.sub(r"[ \t]+\n", "\n", markdown)
    return markdown.strip()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"articles": {}, "vector_store_id": None, "runs": []}
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def write_markdown_files(
    articles: Iterable[Article],
    articles_dir: Path,
    state: dict[str, Any],
) -> tuple[list[tuple[Article, Path, str, str]], dict[str, int]]:
    articles_dir.mkdir(parents=True, exist_ok=True)
    changed: list[tuple[Article, Path, str, str]] = []
    counts = {"added": 0, "updated": 0, "skipped": 0}

    known_articles = state.setdefault("articles", {})

    for article in articles:
        markdown = clean_html_to_markdown(article)
        content_hash = sha256_text(markdown)
        article_key = str(article.id)
        previous = known_articles.get(article_key)
        output_path = articles_dir / f"{article.slug}.md"

        if previous and previous.get("hash") == content_hash:
            counts["skipped"] += 1
            continue

        output_path.write_text(markdown, encoding="utf-8")
        status = "updated" if previous else "added"
        counts[status] += 1
        changed.append((article, output_path, content_hash, status))

    return changed, counts


def estimate_chunks(markdown: str) -> int:
    # OpenAI does final tokenization internally; this gives a stable operational estimate.
    approximate_tokens = max(1, len(markdown) // 4)
    max_tokens = CHUNKING_STRATEGY["static"]["max_chunk_size_tokens"]
    overlap = CHUNKING_STRATEGY["static"]["chunk_overlap_tokens"]
    stride = max_tokens - overlap
    if approximate_tokens <= max_tokens:
        return 1
    return 1 + ((approximate_tokens - max_tokens + stride - 1) // stride)


def vector_stores_api(client: OpenAI) -> Any:
    return getattr(client, "vector_stores", client.beta.vector_stores)


def get_or_create_vector_store(client: OpenAI, state: dict[str, Any]) -> str:
    env_store_id = os.getenv("OPENAI_VECTOR_STORE_ID")
    if env_store_id:
        state["vector_store_id"] = env_store_id
        return env_store_id

    if state.get("vector_store_id"):
        return str(state["vector_store_id"])

    vector_store = vector_stores_api(client).create(name="optibot-support-docs")
    state["vector_store_id"] = vector_store.id
    logging.info("Created vector store: %s", vector_store.id)
    return vector_store.id


def delete_previous_vector_file(client: OpenAI, vector_store_id: str, previous: dict[str, Any]) -> None:
    vector_file_id = previous.get("vector_store_file_id") or previous.get("file_id")
    if not vector_file_id:
        return

    try:
        vector_stores_api(client).files.delete(
            vector_store_id=vector_store_id,
            file_id=vector_file_id,
        )
        logging.info("Detached old vector store file: %s", vector_file_id)
    except Exception as exc:  # noqa: BLE001 - cleanup should not block replacement upload
        logging.warning("Could not detach previous vector file %s: %s", vector_file_id, exc)


def attach_vector_file(client: OpenAI, vector_store_id: str, file_id: str) -> Any:
    files_api = vector_stores_api(client).files
    vector_file = files_api.create(
        vector_store_id=vector_store_id,
        file_id=file_id,
        chunking_strategy=CHUNKING_STRATEGY,
    )

    deadline = time.time() + 90
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            current = files_api.retrieve(vector_store_id=vector_store_id, file_id=file_id)
            status = getattr(current, "status", None)
            if status in {"completed", "failed", "cancelled"}:
                if status != "completed":
                    raise RuntimeError(f"Vector store file {file_id} finished with status={status}")
                return current
            vector_file = current
        except Exception as exc:  # noqa: BLE001 - OpenAI SDK versions raise different NotFound classes
            last_error = exc
            message = str(exc).lower()
            if "404" not in message and "not found" not in message:
                raise
            logging.info("Vector file %s not visible yet; retrying poll", file_id)
        time.sleep(2)

    logging.warning(
        "Timed out waiting for vector file %s to finish indexing; continuing with create response. Last error: %s",
        file_id,
        last_error,
    )
    return vector_file


def upload_delta(
    client: OpenAI,
    vector_store_id: str,
    changed: list[tuple[Article, Path, str, str]],
    state: dict[str, Any],
) -> dict[str, int]:
    counts = {"uploaded_files": 0, "estimated_chunks": 0}
    known_articles = state.setdefault("articles", {})

    for article, path, content_hash, status in changed:
        article_key = str(article.id)
        previous = known_articles.get(article_key, {})

        with path.open("rb") as file_handle:
            uploaded_file = client.files.create(file=file_handle, purpose="assistants")

        vector_file = attach_vector_file(client, vector_store_id, uploaded_file.id)

        if status == "updated":
            delete_previous_vector_file(client, vector_store_id, previous)

        markdown = path.read_text(encoding="utf-8")
        chunks = estimate_chunks(markdown)
        counts["uploaded_files"] += 1
        counts["estimated_chunks"] += chunks

        known_articles[article_key] = {
            "title": article.title,
            "url": article.url,
            "slug": article.slug,
            "path": str(path),
            "updated_at": article.updated_at,
            "hash": content_hash,
            "file_id": uploaded_file.id,
            "vector_store_file_id": vector_file.id,
            "estimated_chunks": chunks,
            "last_uploaded_at": utc_now(),
        }
        logging.info(
            "%s article %s as file=%s vector_file=%s estimated_chunks=%s",
            status.capitalize(),
            article.id,
            uploaded_file.id,
            vector_file.id,
            chunks,
        )

    return counts


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_run_artifact(data_dir: Path, run: dict[str, Any]) -> None:
    logs_dir = data_dir / "state"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "last_run.json").write_text(
        json.dumps(run, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def main() -> int:
    load_dotenv()
    setup_logging()

    data_dir = Path(os.getenv("DATA_DIR", "data"))
    articles_dir = data_dir / "articles"
    state_path = data_dir / "state" / "articles.json"
    locale = os.getenv("OPTISIGNS_LOCALE", "en-us")
    article_limit = env_int("ARTICLE_LIMIT", 30)

    state = load_state(state_path)
    articles = fetch_articles(locale=locale, limit=article_limit)
    changed, scrape_counts = write_markdown_files(articles, articles_dir, state)

    upload_counts = {"uploaded_files": 0, "estimated_chunks": 0}
    vector_store_id = state.get("vector_store_id") or os.getenv("OPENAI_VECTOR_STORE_ID")

    if changed:
        client = OpenAI()
        vector_store_id = get_or_create_vector_store(client, state)
        upload_counts = upload_delta(client, vector_store_id, changed, state)
    else:
        logging.info("No article changes detected; skipping OpenAI upload.")

    run = {
        "finished_at": utc_now(),
        "locale": locale,
        "article_limit": article_limit,
        "scraped_articles": len(articles),
        "vector_store_id": vector_store_id,
        "system_prompt": SYSTEM_PROMPT,
        "chunking_strategy": CHUNKING_STRATEGY,
        **scrape_counts,
        **upload_counts,
    }
    state.setdefault("runs", []).append(run)
    state["runs"] = state["runs"][-10:]

    save_state(state_path, state)
    write_run_artifact(data_dir, run)
    logging.info("Run summary: %s", json.dumps(run, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())





