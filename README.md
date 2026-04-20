# Prompt Processing System

## Overview

This repository contains a reference implementation for a highly‑available prompt processing service.  The goal of the project is to accept untrusted prompt requests over a network, dispatch them to a language model (LLM) safely in the background, optimise for cost by caching semantically equivalent requests, and gracefully handle spikes in demand and service failures.  The design choices and implementation details here provide a starting point; you are encouraged to adapt the code and infrastructure to suit your own environment and provider.

Key features include:

* **REST API** built with [FastAPI](https://fastapi.tiangolo.com/).  Clients post prompts to an endpoint and receive a task identifier.  Additional endpoints allow polling for task status and retrieving final results.
* **Distributed task queue** powered by [Celery](https://docs.celeryq.dev/).  Tasks are acknowledged only once they complete (late acknowledgement), ensuring unfinished work is redelivered if a worker crashes.  Celery can scale horizontally across many worker processes or hosts; concurrency is configurable.
* **Semantic caching** to avoid redundant LLM calls.  Incoming prompts are converted into vector embeddings and compared against previously cached prompts.  If a new prompt is sufficiently similar (above a configurable threshold) to one in the cache, the cached response is returned instead of re‑calling the provider.  This technique, described in industry blogs, converts prompts into vector embeddings and uses similarity search to reuse answers for paraphrased questions【87830182997466†L231-L345】.
* **Global rate limiter** implementing the token‑bucket/sliding‑window pattern on top of Redis.  The limiter enforces an average rate of 300 provider calls per minute across all workers and allows controlled bursts.  Each request consumes a token; tokens are replenished at a fixed rate.  When the bucket is empty, calls are delayed until tokens become available【549830084260922†L20-L33】.
* **Crash‑tolerant execution**.  Celery tasks are durable by default; messages live in a persistent queue and are only removed once acknowledged.  If a worker crashes after picking up a task but before acknowledging it, the task will be redelivered to another worker.  Enabling `task_acks_late=True` and setting `worker_prefetch_multiplier=1` ensures that a task is only acknowledged when finished and will be retried in the event of a crash【961534211051372†L122-L139】.

The remainder of this document explains how to run the service, customise it, and understand the underlying design decisions.

## Architecture

At a high level the system comprises three cooperating components:

1. **API server** (see `app.py`):
   * Exposes REST endpoints to accept prompts and return results.
   * Enqueues work onto the Celery broker using `delay()`.
   * Reads task results from the Celery result backend.
2. **Worker processes** (see `tasks.py`):
   * Implement the `process_prompt` task that performs the actual LLM call.
   * Consult the semantic cache before making an expensive provider call.  If a cached answer satisfies the similarity threshold, it is returned immediately; otherwise the provider is called and the result is cached for future use.
   * Use the global rate limiter to ensure that provider calls do not exceed **300 requests per minute**.  If the bucket is empty, the task waits until tokens replenish.
3. **Infrastructure services**: a **message broker** (e.g. RabbitMQ or Redis) for Celery, a **result backend** (e.g. Redis) to store task results, and **Redis** itself to back the global rate limiter and optionally to persist the cache.  These services can be run locally via Docker or hosted in the cloud.  Redis must be accessible by all worker instances to enforce a global rate limit.

The following sequence diagram illustrates how a prompt flows through the system:

1. A client POSTs a prompt to `/prompt`.
2. The API server enqueues a `process_prompt` task with a unique ID and returns that ID to the client.
3. A worker picks up the task from the broker.  It computes an embedding for the prompt and checks the semantic cache for a similar prompt.  If a match above the threshold is found, the cached response is returned immediately.
4. If no cached answer exists, the worker consults the global rate limiter.  When a token is available, it calls the LLM (or provider) to generate a response.
5. The result is stored in the cache and returned to Celery.  The task is acknowledged only at this point.  If the worker crashes before acknowledgement, Celery redelivers the task to another worker【961534211051372†L122-L139】.
6. The client polls `/status/{task_id}` or `/result/{task_id}` to retrieve the final answer.

## Prerequisites

Before you can run the service, you will need:

1. **Python 3.9+** installed on your machine.  The code was developed and tested against Python 3.13.
2. **Redis** running locally.  Redis is used both as the Celery broker/result backend (optional) and as the data store for the rate limiter.  You can spin up Redis via Docker:

```bash
docker run -p 6379:6379 redis:7
```

3. (Optional) **RabbitMQ** if you prefer it over Redis as the Celery broker.  The default configuration uses Redis for both broker and result backend.

4. A working LLM provider account and API key (e.g. OpenAI).  In this reference implementation the provider call is stubbed out for simplicity; see the section on [integrating real providers](#integrating-a-real-provider) for instructions.

## Setup

Clone the repository (or copy the files into your project) and install dependencies.  It is recommended to use a virtual environment:

```bash
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

Create a `.env` file in the project root and set the following environment variables as needed:

```env
CELERY_BROKER_URL=redis://localhost:6379/0
CELERY_RESULT_BACKEND=redis://localhost:6379/1
REDIS_URL=redis://localhost:6379/2
RATE_LIMIT=300        # number of provider calls allowed per minute
CACHE_THRESHOLD=0.85  # similarity threshold for semantic cache
OPENAI_API_KEY=sk-... # optional: used if you integrate the provider
```

## Running the API and workers

1. **Start the Celery worker**.  This process pulls tasks from the queue and processes them.  The `--concurrency` flag controls how many tasks run in parallel.  Adjust it according to your CPU cores and workload pattern.

```bash
celery -A tasks worker --loglevel=info --concurrency=4
```

By default Celery will use the broker and backend specified in your environment variables.  The worker uses `task_acks_late=True` and `worker_prefetch_multiplier=1` to ensure tasks are only acknowledged after completion so that they can be retried on failure【961534211051372†L122-L139】.

2. **Start the API server**.  The API is built with FastAPI and served via Uvicorn:

```bash
uvicorn app:app --reload
```

The server will listen on `http://127.0.0.1:8000`.  You can view interactive documentation at `/docs`.

## API endpoints

* `POST /prompt` — Accepts a JSON payload containing a `prompt` string.  Returns an identifier for the submitted task.
* `GET /status/{task_id}` — Returns the current state of the task (`PENDING`, `STARTED`, `SUCCESS`, `FAILURE`) and (once complete) the response.
* `GET /result/{task_id}` — Shortcut that waits until the result is ready and then returns it.  This endpoint should be used cautiously, as it blocks until completion.

Example usage with `curl`:

```bash
# submit a prompt
curl -X POST http://127.0.0.1:8000/prompt -H "Content-Type: application/json" \
     -d '{"prompt": "Summarize the factors that led to the fall of the Roman Empire."}'

# the response contains a task_id, e.g. {"task_id": "60b8b23e-..."}

# poll for status
curl http://127.0.0.1:8000/status/60b8b23e-...

# once status is SUCCESS, fetch the result
curl http://127.0.0.1:8000/result/60b8b23e-...
```

## Integrating a real provider

The reference implementation uses a simple stub to simulate an LLM call (it simply reverses the input text) for demonstration purposes.  To hook into a real provider (e.g. OpenAI, Anthropic or a self‑hosted model), edit `provider.py` and replace the `call_llm` function with your provider’s SDK.  Do not forget to respect the provider’s rate limits and error handling semantics.

Providers often enforce strict quotas such as 60 calls per minute.  Because the system as a whole may use many worker processes, you cannot simply rely on one process’s rate limiting.  The rate limiter in `rate_limiter.py` implements a sliding‑window counter in Redis and enforces an average rate across all workers.  Each task calls `await rate_limiter.wait_for_token()` before sending a request.  The underlying algorithm adds a timestamp to a sorted set and counts the number of entries in the last minute; if the count exceeds the configured limit it waits until some entries expire.  This design follows the principles of token‑bucket and sliding‑window throttling【549830084260922†L20-L33】.

## Scaling and reliability considerations

* **Horizontal scaling:** run multiple worker instances across different machines.  Because tasks are acknowledged only after completion, failed or crashed workers will not lose tasks.  Celery ensures messages remain on the queue until acknowledged【961534211051372†L122-L139】.
* **Idempotent tasks:** since tasks can be retried after crashes, tasks should be idempotent.  Avoid side effects that cannot be rolled back, or ensure that repeated execution produces the same result.
* **Separate Redis instances:** use separate Redis databases (or even separate Redis clusters) for the broker, result backend, rate limiter and cache to avoid resource contention and accidental data eviction【814074658320951†L144-L159】.
* **Cache persistence:** the in‑memory semantic cache provided here is a starting point.  For production use, consider a persistent vector store such as [Redis Vector Similarity](https://redis.io/docs/interact/search-and-query/indexing/vector-similarity/), [FAISS](https://github.com/facebookresearch/faiss), [Pinecone](https://www.pinecone.io/), or [Chroma](https://www.trychroma.com/) to allow the cache to survive process restarts and scale to millions of entries【87830182997466†L360-L379】.
* **Monitoring:** watch your queue lengths, worker health and rate limiter metrics.  Celery provides built‑in metrics and can be integrated with tools like Prometheus and Grafana.  Alerts help you add or remove workers as needed.

## Extending this project 

This repository is a skeleton.  Feel free to extend it by:

* Adding authentication and per‑user quotas.
* Implementing multi‑tenant rate limiting (bucket per user or API key).
* Logging and tracing requests for debugging and compliance.
* Exposing metrics endpoints for Prometheus.

We hope this serves as a solid starting point for your own prompt processing infrastructure.  Contributions and improvements are welcome!
