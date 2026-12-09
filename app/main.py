from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import (
    DEFAULT_SYSTEM_PROMPT,
    AppSettingsUpdate,
    load_settings,
    save_settings,
)
from app.github_client import (
    GitHubAPIError,
    fetch_files_at_ref,
    get_authenticated_user,
    get_pr_detail,
    list_open_prs,
    submit_comment_review,
)
from app.llm_reviewer import (
    LLMError,
    generate_review_draft,
    humanize_comment,
    test_llm_connection,
)
from app.models import GenerateReviewRequest, SubmitReviewRequest

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="vllm-ascend PR Auto-Review Workbench", version="1.0.0")


class HumanizeRequest(BaseModel):
    body: str
    language: Literal["en", "zh"] = "en"
    code_snippet: str = ""


@app.get("/api/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/api/settings")
async def get_settings() -> dict:
    settings = load_settings()
    return {
        "settings": settings.masked(),
        "default_system_prompt": DEFAULT_SYSTEM_PROMPT,
    }


@app.put("/api/settings")
async def update_settings(payload: AppSettingsUpdate) -> dict:
    updated = save_settings(payload)
    return {"settings": updated.masked()}


@app.get("/api/github/me")
async def github_me() -> dict:
    settings = load_settings()
    try:
        return await get_authenticated_user(settings)
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.post("/api/llm/test")
async def llm_test() -> dict:
    settings = load_settings()
    try:
        return await test_llm_connection(settings)
    except LLMError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.get("/api/prs")
async def api_list_prs(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=50),
    exclude_draft: bool = Query(True),
    exclude_approved: bool = Query(True),
    search: str = Query(""),
) -> dict:
    settings = load_settings()
    try:
        return await list_open_prs(
            settings=settings,
            page=page,
            per_page=per_page,
            exclude_draft=exclude_draft,
            exclude_approved=exclude_approved,
            search=search,
        )
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.get("/api/prs/{pr_number}")
async def api_get_pr(pr_number: int) -> dict:
    settings = load_settings()
    try:
        detail = await get_pr_detail(settings=settings, pr_number=pr_number)
        return detail.model_dump()
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.post("/api/prs/{pr_number}/generate")
async def api_generate_review(pr_number: int, req: GenerateReviewRequest) -> dict:
    settings = load_settings()
    try:
        pr = await get_pr_detail(settings=settings, pr_number=pr_number)
        file_sources: dict[str, str] = {}
        if req.include_surrounding_context and pr.head_sha:
            target_paths = [
                f.filename
                for f in pr.files
                if f.patch
                and f.status != "removed"
                and (not req.selected_files or f.filename in req.selected_files)
            ]
            file_sources = await fetch_files_at_ref(
                settings=settings,
                file_paths=target_paths,
                ref=pr.head_sha,
            )
        result = await generate_review_draft(
            settings=settings,
            pr=pr,
            req=req,
            file_sources=file_sources,
        )
        return result.model_dump()
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except LLMError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.post("/api/prs/{pr_number}/submit")
async def api_submit_review(pr_number: int, req: SubmitReviewRequest) -> dict:
    settings = load_settings()
    try:
        result = await submit_comment_review(settings=settings, pr_number=pr_number, req=req)
        return result.model_dump()
    except GitHubAPIError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@app.post("/api/comments/humanize")
async def api_humanize_comment(req: HumanizeRequest) -> dict:
    settings = load_settings()
    try:
        rewritten = await humanize_comment(
            settings=settings,
            body=req.body,
            language=req.language,
            code_snippet=req.code_snippet,
        )
        return {"body": rewritten}
    except LLMError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
