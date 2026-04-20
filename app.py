"""
FastAPI application exposing REST endpoints for prompt submission and result
retrieval.  It delegates heavy work to Celery tasks defined in
``tasks.py``.

Use this app with Uvicorn:

    uvicorn app:app --reload

The interactive API documentation is available at ``/docs`` when running
locally.
"""

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from celery.result import AsyncResult
from fastapi.responses import JSONResponse

from .tasks import process_prompt, celery_app


app = FastAPI(title="Prompt Processing Service", version="1.0.0")


class PromptRequest(BaseModel):
    """Schema for incoming prompt requests."""
    prompt: str = Field(..., description="The natural‑language prompt to be processed")


@app.post("/prompt")
async def submit_prompt(req: PromptRequest) -> dict:
    """Accept a prompt and enqueue it for processing.

    Returns a unique task identifier that can be used to check status or
    retrieve the result later.
    """
    # dispatch task asynchronously
    task = process_prompt.delay(req.prompt)
    return {"task_id": task.id}


@app.get("/status/{task_id}")
async def get_status(task_id: str) -> dict:
    """Return the current status and, if available, the result of a task.

    Possible states are ``PENDING`` (queued or executing), ``STARTED``,
    ``SUCCESS``, and ``FAILURE``.  When state is ``SUCCESS`` the response
    contains the processed result; when ``FAILURE`` the error details are
    included.
    """
    result = AsyncResult(task_id, app=celery_app)
    state = result.state
    response: dict[str, object] = {"state": state}
    if state == "SUCCESS":
        response["result"] = result.result
    elif state == "FAILURE":
        # Celery stores exceptions in result.result on failure
        response["error"] = str(result.result)
    return response


@app.get("/result/{task_id}")
async def get_result(task_id: str) -> dict:
    """Block until a task completes and return its result.

    Use this endpoint sparingly.  It waits on the Celery result and may
    delay the response if the task takes a long time to finish.
    """
    result = AsyncResult(task_id, app=celery_app)
    try:
        data = result.get(timeout=None)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Task failed: {exc}") from exc
    return {"result": data}