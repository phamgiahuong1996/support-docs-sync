# Support Docs Sync

Production-style take-home pipeline: scrape OptiSigns support articles from the Zendesk Help Center API, normalize article HTML into Markdown, detect content deltas with hashes, and upload only new or updated Markdown files to an OpenAI Vector Store for an Assistant with File Search.

## Setup

Create `.env` from `.env.sample` and set the required secrets:

```bash
OPENAI_API_KEY=sk-proj-...
OPENAI_VECTOR_STORE_ID=vs_6a29015d694c8191815a44f3a2b65487
ARTICLE_LIMIT=30
SEED_SEARCH_QUERIES=YouTube
```

Create an OpenAI Assistant with File Search enabled and attach the vector store. System prompt used in the take-home:

```text
You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply.
```

## Run Locally

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

The job writes Markdown to `data/articles`, stores article hashes in `data/state/articles.json`, and writes the latest run summary to `data/state/last_run.json`.

## Docker

```bash
docker build -t support-docs-sync .
docker run --rm -e OPENAI_API_KEY=sk-proj-... -e OPENAI_VECTOR_STORE_ID=vs_... support-docs-sync
```

The container runs `python main.py` once and exits.

## Daily Job

Deployed as a DigitalOcean App Platform scheduled job.

- Command: `python main.py`
- Schedule: `0 3 * * *`
- Evidence: `images/schedule-job-1.png`, `images/schedule-job-2.png`
- Latest local artifact: `data/state/last_run.json`

Latest verified run summary: `scraped_articles=35`, `updated=35`, `added=0`, `skipped=0`, `uploaded_files=35`, `estimated_chunks=73`.

## Chunking

OpenAI vector store upload uses static chunking: `max_chunk_size_tokens=800`, `chunk_overlap_tokens=200`. The script logs deterministic estimated chunk counts because final tokenization is handled by OpenAI.

## Sanity Check

Playground question: `How do I add a YouTube video?`

Assistant answer screenshot with cited URL: `images/test-result.png`.
