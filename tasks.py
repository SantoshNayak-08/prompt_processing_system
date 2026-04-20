"""
Celery task definitions and configuration for the prompt processor.

This module defines a ``process_prompt`` task that performs semantic
caching, rate limiting, and calls the underlying language model provider.
The Celery application is configured to acknowledge tasks late and
prefetch only one extra message per worker, which ensures that tasks
aren't lost if a worker crashes mid‑execution【961534211051372†L122-L139】.
"""

import os
from celery import Celery

# Import cache, rate limiter and provider after creating Celery instance
from .caching import cache  # noqa: E402  # imported after Celery for readability
from .rate_limiter import rate_limiter  # noqa: E402
from .provider import call_llm  # noqa: E402


def make_celery_app() -> Celery:
    """Construct and configure a Celery application.

    Configuration is drawn from environment variables to allow easy
    adaptation between development, staging and production.  If no
    environment variables are set, sensible defaults using Redis are
    applied.
    """
    broker_url = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    result_backend = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/1")
    app = Celery(
        "prompt_processor",
        broker=broker_url,
        backend=result_backend,
    )
    # Task acknowledgement settings: only ack once task completes
    app.conf.update(
        task_acks_late=True,
        worker_prefetch_multiplier=1,
    )
    return app


# Global Celery app used throughout the project
celery_app: Celery = make_celery_app()


@celery_app.task(bind=True)
def process_prompt(self, prompt: str) -> dict:
    """Handle a single prompt request.

    The logic is as follows:

    1. Compute an embedding of the prompt and query the semantic cache.
       If a semantically similar prompt exists above the configured
       similarity threshold, return the cached response.
    2. Acquire a rate‑limiting token (wait if necessary) to ensure
       provider calls do not exceed the allowed rate.
    3. Call the underlying LLM provider (via ``call_llm``).
    4. Store the new prompt/response pair in the cache for future reuse.
    5. Return a dictionary indicating whether the result was cached and
       containing the actual response.
    """
    # Step 1: check semantic cache
    cached_response, similarity = cache.get(prompt)
    if cached_response is not None:
        return {
            "cached": True,
            "similarity": float(similarity),
            "response": cached_response,
        }

    # Step 2: respect global rate limits
    # block until a token becomes available
    rate_limiter.wait_for_token()

    # Step 3: call the provider
    response_text = call_llm(prompt)

    # Step 4: store in cache
    cache.add(prompt, response_text)

    return {
        "cached": False,
        "response": response_text,
    }