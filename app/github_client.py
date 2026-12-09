from __future__ import annotations

import asyncio
from typing import Any, Optional

from urllib.parse import quote

import httpx

from app.config import AppSettings
from app.diff_parser import parse_patch
from app.models import (
    DiffFile,
    ExistingComment,
    ExistingReview,
    PRDetail,
    PRLabel,
    PRSummary,
    SubmitReviewRequest,
    SubmitReviewResponse,
)

GITHUB_API_BASE = "https://api.github.com"


class GitHubAPIError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _build_client(settings: AppSettings) -> httpx.AsyncClient:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "vllm-ascend-pr-reviewer/1.0",
    }
    if settings.github_token.strip():
        headers["Authorization"] = f"Bearer {settings.github_token.strip()}"

    kwargs: dict[str, Any] = {
        "base_url": GITHUB_API_BASE,
        "headers": headers,
        "timeout": httpx.Timeout(30.0, connect=15.0),
        "follow_redirects": True,
    }
    if settings.proxy_url.strip():
        kwargs["proxy"] = settings.proxy_url.strip()
        kwargs["trust_env"] = False
    else:
        kwargs["trust_env"] = True

    return httpx.AsyncClient(**kwargs)


def _extract_error(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        msg = data.get("message", resp.text)
        errors = data.get("errors")
        if errors:
            return f"{msg} | details: {errors}"
        return msg
    except Exception:
        return resp.text or f"HTTP {resp.status_code}"


def evaluate_reviews(
    reviews: list[dict[str, Any]],
    current_user: Optional[str] = None,
    head_sha: str = "",
) -> dict[str, Any]:
    """Compute approval status and current user's review history from GitHub review events.

    On GitHub, a reviewer's latest decisive state (APPROVED / CHANGES_REQUESTED / DISMISSED)
    determines whether they currently approve the PR; subsequent COMMENTED reviews do not
    revoke a previous APPROVED state.
    """
    latest_decisive_by_user: dict[str, str] = {}
    my_latest_sha = ""
    reviewed_by_me = False

    for rev in reviews:
        user_obj = rev.get("user") or {}
        login = user_obj.get("login", "")
        state = (rev.get("state") or "").upper()
        commit_id = rev.get("commit_id") or ""

        if login and state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            latest_decisive_by_user[login] = state

        if current_user and login.lower() == current_user.lower() and state != "PENDING":
            reviewed_by_me = True
            if commit_id:
                my_latest_sha = commit_id

    approvers = [u for u, st in latest_decisive_by_user.items() if st == "APPROVED"]
    changes_req = [
        u for u, st in latest_decisive_by_user.items() if st == "CHANGES_REQUESTED"
    ]
    has_new_commits = bool(
        reviewed_by_me and head_sha and my_latest_sha and my_latest_sha != head_sha
    )

    return {
        "is_approved": len(approvers) > 0,
        "approvers": approvers,
        "changes_requested_by": changes_req,
        "review_count": len(reviews),
        "reviewed_by_me": reviewed_by_me,
        "reviewed_my_latest_sha": my_latest_sha,
        "has_new_commits_since_my_review": has_new_commits,
    }


async def get_authenticated_user(settings: AppSettings) -> dict[str, Any]:
    if not settings.github_token.strip():
        return {"authenticated": False, "login": "", "rate_limit": None}

    async with _build_client(settings) as client:
        resp = await client.get("/user")
        rate_remaining = resp.headers.get("X-RateLimit-Remaining")
        rate_limit = resp.headers.get("X-RateLimit-Limit")
        if resp.status_code != 200:
            raise GitHubAPIError(resp.status_code, _extract_error(resp))
        data = resp.json()
        return {
            "authenticated": True,
            "login": data.get("login", ""),
            "avatar_url": data.get("avatar_url", ""),
            "name": data.get("name") or data.get("login", ""),
            "rate_limit": {
                "remaining": int(rate_remaining) if rate_remaining else None,
                "limit": int(rate_limit) if rate_limit else None,
            },
        }


async def list_open_prs(
    settings: AppSettings,
    page: int = 1,
    per_page: int = 20,
    exclude_draft: bool = True,
    exclude_approved: bool = True,
    search: str = "",
) -> dict[str, Any]:
    owner = settings.github_owner.strip()
    repo = settings.github_repo.strip()

    async with _build_client(settings) as client:
        current_user = ""
        if settings.github_token.strip():
            try:
                user_resp = await client.get("/user")
                if user_resp.status_code == 200:
                    current_user = user_resp.json().get("login", "")
            except Exception:
                current_user = ""

        resp = await client.get(
            f"/repos/{owner}/{repo}/pulls",
            params={
                "state": "open",
                "sort": "updated",
                "direction": "desc",
                "per_page": min(max(per_page, 1), 50),
                "page": max(page, 1),
            },
        )
        if resp.status_code != 200:
            raise GitHubAPIError(resp.status_code, _extract_error(resp))

        raw_prs: list[dict[str, Any]] = resp.json()
        rate_remaining = resp.headers.get("X-RateLimit-Remaining")
        rate_limit = resp.headers.get("X-RateLimit-Limit")

        # Pre-filter draft and search text before fetching reviews to save API quota
        candidates: list[dict[str, Any]] = []
        q = search.strip().lower()
        for pr in raw_prs:
            if exclude_draft and pr.get("draft"):
                continue
            if q:
                haystack = " ".join(
                    [
                        str(pr.get("number", "")),
                        pr.get("title", ""),
                        (pr.get("user") or {}).get("login", ""),
                        " ".join(lb.get("name", "") for lb in (pr.get("labels") or [])),
                    ]
                ).lower()
                if q not in haystack:
                    continue
            candidates.append(pr)

        sem = asyncio.Semaphore(8)

        async def fetch_reviews_for_pr(pr_item: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            num = pr_item["number"]
            async with sem:
                r = await client.get(
                    f"/repos/{owner}/{repo}/pulls/{num}/reviews",
                    params={"per_page": 100},
                )
                if r.status_code == 200:
                    return pr_item, r.json()
                return pr_item, []

        enriched = await asyncio.gather(*(fetch_reviews_for_pr(p) for p in candidates))

        items: list[PRSummary] = []
        filtered_approved_count = 0

        for pr, reviews in enriched:
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            user = pr.get("user") or {}
            head_sha = head.get("sha", "")

            rev_info = evaluate_reviews(reviews, current_user=current_user, head_sha=head_sha)
            if exclude_approved and rev_info["is_approved"]:
                filtered_approved_count += 1
                continue

            items.append(
                PRSummary(
                    number=pr["number"],
                    title=pr.get("title", ""),
                    html_url=pr.get("html_url", ""),
                    author=user.get("login", ""),
                    author_avatar=user.get("avatar_url", ""),
                    draft=bool(pr.get("draft")),
                    created_at=pr.get("created_at", ""),
                    updated_at=pr.get("updated_at", ""),
                    head_sha=head_sha,
                    head_ref=head.get("ref", ""),
                    base_ref=base.get("ref", ""),
                    labels=[
                        PRLabel(name=lb.get("name", ""), color=lb.get("color", "6e7681"))
                        for lb in (pr.get("labels") or [])
                    ],
                    **rev_info,
                )
            )

        return {
            "repo": f"{owner}/{repo}",
            "page": page,
            "fetched_open_count": len(raw_prs),
            "filtered_approved_count": filtered_approved_count,
            "current_user": current_user,
            "rate_limit": {
                "remaining": int(rate_remaining) if rate_remaining else None,
                "limit": int(rate_limit) if rate_limit else None,
            },
            "items": [item.model_dump() for item in items],
        }


def _is_ci_noise_comment(user: str, body: str) -> bool:
    """Filter out pure CI command triggers or boilerplate status banners while keeping real feedback."""
    text = (body or "").strip()
    if not text:
        return True
    lower = text.lower()
    if lower.startswith(("/run", "/e2e", "/test", "/retest", "/lgtm", "/approve")):
        return True
    noise_markers = (
        "[bot]: run command accepted",
        "e2e has been queued",
        "thanks for your pull request",
        "all committers have signed the cla",
        "coverage report",
        "codecov",
        "pre-commit.ci",
    )
    if any(m in lower for m in noise_markers):
        return True
    if user.lower() in {"github-actions[bot]", "codecov[bot]", "claassistant"} and len(text) < 500:
        return True
    return False


async def get_pr_detail(settings: AppSettings, pr_number: int) -> PRDetail:
    owner = settings.github_owner.strip()
    repo = settings.github_repo.strip()

    async with _build_client(settings) as client:
        pr_resp, files_resp, reviews_resp, review_cmts_resp, issue_cmts_resp = await asyncio.gather(
            client.get(f"/repos/{owner}/{repo}/pulls/{pr_number}"),
            client.get(
                f"/repos/{owner}/{repo}/pulls/{pr_number}/files",
                params={"per_page": 100},
            ),
            client.get(
                f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews",
                params={"per_page": 100},
            ),
            client.get(
                f"/repos/{owner}/{repo}/pulls/{pr_number}/comments",
                params={"per_page": 100},
            ),
            client.get(
                f"/repos/{owner}/{repo}/issues/{pr_number}/comments",
                params={"per_page": 100},
            ),
        )

        if pr_resp.status_code != 200:
            raise GitHubAPIError(pr_resp.status_code, _extract_error(pr_resp))
        if files_resp.status_code != 200:
            raise GitHubAPIError(files_resp.status_code, _extract_error(files_resp))

        pr = pr_resp.json()
        raw_files = files_resp.json()
        raw_reviews = reviews_resp.json() if reviews_resp.status_code == 200 else []
        raw_review_cmts = review_cmts_resp.json() if review_cmts_resp.status_code == 200 else []
        raw_issue_cmts = issue_cmts_resp.json() if issue_cmts_resp.status_code == 200 else []

        head = pr.get("head") or {}
        base = pr.get("base") or {}
        user = pr.get("user") or {}
        rev_info = evaluate_reviews(raw_reviews, head_sha=head.get("sha", ""))

        diff_files: list[DiffFile] = []
        for f in raw_files:
            patch = f.get("patch") or ""
            lines, valid_right, valid_left = parse_patch(patch)
            diff_files.append(
                DiffFile(
                    filename=f.get("filename", ""),
                    status=f.get("status", "modified"),
                    additions=int(f.get("additions", 0)),
                    deletions=int(f.get("deletions", 0)),
                    changes=int(f.get("changes", 0)),
                    patch=patch,
                    lines=lines,
                    valid_right_lines=valid_right,
                    valid_left_lines=valid_left,
                    truncated=not bool(patch) and int(f.get("changes", 0)) > 0,
                )
            )

        existing_reviews = [
            ExistingReview(
                id=r.get("id", 0),
                user=(r.get("user") or {}).get("login", ""),
                state=(r.get("state") or "").upper(),
                body=r.get("body") or "",
                commit_id=r.get("commit_id") or "",
                submitted_at=r.get("submitted_at") or "",
                html_url=r.get("html_url") or "",
            )
            for r in raw_reviews
        ]

        existing_comments: list[ExistingComment] = []
        for rc in raw_review_cmts:
            rc_user = (rc.get("user") or {}).get("login", "")
            rc_body = (rc.get("body") or "").strip()
            if not rc_body:
                continue
            existing_comments.append(
                ExistingComment(
                    source="review_comment",
                    user=rc_user,
                    body=rc_body,
                    path=rc.get("path") or "",
                    line=rc.get("line") or rc.get("original_line"),
                    created_at=rc.get("created_at") or "",
                )
            )

        for r in raw_reviews:
            r_user = (r.get("user") or {}).get("login", "")
            r_body = (r.get("body") or "").strip()
            if r_body and not _is_ci_noise_comment(r_user, r_body):
                existing_comments.append(
                    ExistingComment(
                        source="review_body",
                        user=r_user,
                        body=r_body,
                        created_at=r.get("submitted_at") or "",
                    )
                )

        for ic in raw_issue_cmts:
            ic_user = (ic.get("user") or {}).get("login", "")
            ic_body = (ic.get("body") or "").strip()
            if not _is_ci_noise_comment(ic_user, ic_body):
                existing_comments.append(
                    ExistingComment(
                        source="issue_comment",
                        user=ic_user,
                        body=ic_body,
                        created_at=ic.get("created_at") or "",
                    )
                )

        return PRDetail(
            number=pr["number"],
            title=pr.get("title", ""),
            body=pr.get("body") or "",
            html_url=pr.get("html_url", ""),
            state=pr.get("state", "open"),
            draft=bool(pr.get("draft")),
            author=user.get("login", ""),
            author_avatar=user.get("avatar_url", ""),
            head_sha=head.get("sha", ""),
            head_ref=head.get("ref", ""),
            base_ref=base.get("ref", ""),
            created_at=pr.get("created_at", ""),
            updated_at=pr.get("updated_at", ""),
            additions=int(pr.get("additions", 0)),
            deletions=int(pr.get("deletions", 0)),
            changed_files=int(pr.get("changed_files", len(diff_files))),
            labels=[
                PRLabel(name=lb.get("name", ""), color=lb.get("color", "6e7681"))
                for lb in (pr.get("labels") or [])
            ],
            is_approved=rev_info["is_approved"],
            approvers=rev_info["approvers"],
            existing_reviews=existing_reviews,
            existing_comments=existing_comments,
            files=diff_files,
        )


async def fetch_files_at_ref(
    settings: AppSettings,
    file_paths: list[str],
    ref: str,
    max_files: int = 12,
    max_bytes_per_file: int = 200_000,
) -> dict[str, str]:
    """Fetch raw file contents at a specific commit SHA to provide surrounding function/class context."""
    if not file_paths or not ref:
        return {}

    owner = settings.github_owner.strip()
    repo = settings.github_repo.strip()
    targets = file_paths[:max_files]
    sem = asyncio.Semaphore(6)
    results: dict[str, str] = {}

    async with _build_client(settings) as client:
        async def _fetch_one(path: str) -> None:
            encoded_path = quote(path.lstrip("/"), safe="/")
            async with sem:
                try:
                    resp = await client.get(
                        f"/repos/{owner}/{repo}/contents/{encoded_path}",
                        params={"ref": ref},
                        headers={"Accept": "application/vnd.github.raw+json"},
                    )
                    if resp.status_code == 200 and len(resp.content) <= max_bytes_per_file:
                        # Skip binary files containing null bytes
                        if b"\x00" not in resp.content[:4096]:
                            results[path] = resp.text
                except Exception:
                    return

        await asyncio.gather(*(_fetch_one(p) for p in targets))

    return results


async def submit_comment_review(
    settings: AppSettings,
    pr_number: int,
    req: SubmitReviewRequest,
) -> SubmitReviewResponse:
    """Submit a single batched GitHub Pull Request Review with event strictly fixed to COMMENT."""
    comments_payload = [
        {
            "path": c.path.strip(),
            "line": int(c.line),
            "side": c.side,
            "body": c.body.strip(),
        }
        for c in req.comments
        if c.body.strip() and c.path.strip() and c.line > 0
    ]

    summary_body = req.summary.strip()
    if not summary_body and not comments_payload:
        raise GitHubAPIError(400, "至少需要填写总评内容或勾选一条行内检视意见。")

    payload: dict[str, Any] = {
        "commit_id": req.commit_id.strip(),
        "event": "COMMENT",
        "body": summary_body,
    }
    if comments_payload:
        payload["comments"] = comments_payload

    if req.dry_run:
        return SubmitReviewResponse(
            dry_run=True,
            event="COMMENT",
            submitted_comment_count=len(comments_payload),
            payload_preview=payload,
        )

    if not settings.github_token.strip():
        raise GitHubAPIError(401, "未配置 GitHub Token，请先在右上角「设置」中填写具备 public_repo 权限的 Token。")

    owner = settings.github_owner.strip()
    repo = settings.github_repo.strip()

    async with _build_client(settings) as client:
        resp = await client.post(
            f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews",
            json=payload,
        )
        if resp.status_code not in (200, 201):
            raise GitHubAPIError(resp.status_code, _extract_error(resp))

        data = resp.json()
        return SubmitReviewResponse(
            dry_run=False,
            event="COMMENT",
            review_id=data.get("id"),
            html_url=data.get("html_url", ""),
            submitted_comment_count=len(comments_payload),
            payload_preview=payload,
        )
