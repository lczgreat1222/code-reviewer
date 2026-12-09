from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class PRLabel(BaseModel):
    name: str
    color: str = "6e7681"


class PRSummary(BaseModel):
    number: int
    title: str
    html_url: str
    author: str
    author_avatar: str = ""
    draft: bool = False
    created_at: str = ""
    updated_at: str = ""
    head_sha: str = ""
    head_ref: str = ""
    base_ref: str = ""
    labels: list[PRLabel] = Field(default_factory=list)
    is_approved: bool = False
    approvers: list[str] = Field(default_factory=list)
    changes_requested_by: list[str] = Field(default_factory=list)
    review_count: int = 0
    reviewed_by_me: bool = False
    reviewed_my_latest_sha: str = ""
    has_new_commits_since_my_review: bool = False


class DiffLine(BaseModel):
    kind: Literal["hunk", "add", "del", "context"]
    old_line: Optional[int] = None
    new_line: Optional[int] = None
    content: str


class DiffFile(BaseModel):
    filename: str
    status: str = "modified"
    additions: int = 0
    deletions: int = 0
    changes: int = 0
    patch: str = ""
    lines: list[DiffLine] = Field(default_factory=list)
    valid_right_lines: list[int] = Field(default_factory=list)
    valid_left_lines: list[int] = Field(default_factory=list)
    truncated: bool = False


class ExistingReview(BaseModel):
    id: int
    user: str
    state: str
    body: str = ""
    commit_id: str = ""
    submitted_at: str = ""
    html_url: str = ""


class ExistingComment(BaseModel):
    source: Literal["review_comment", "issue_comment", "review_body"]
    user: str
    body: str
    path: str = ""
    line: Optional[int] = None
    created_at: str = ""


class PRDetail(BaseModel):
    number: int
    title: str
    body: str = ""
    html_url: str
    state: str
    draft: bool = False
    author: str
    author_avatar: str = ""
    head_sha: str
    head_ref: str
    base_ref: str
    created_at: str = ""
    updated_at: str = ""
    additions: int = 0
    deletions: int = 0
    changed_files: int = 0
    labels: list[PRLabel] = Field(default_factory=list)
    is_approved: bool = False
    approvers: list[str] = Field(default_factory=list)
    existing_reviews: list[ExistingReview] = Field(default_factory=list)
    existing_comments: list[ExistingComment] = Field(default_factory=list)
    files: list[DiffFile] = Field(default_factory=list)


class ReviewCommentDraft(BaseModel):
    id: str
    path: str
    line: int
    side: Literal["RIGHT", "LEFT"] = "RIGHT"
    category: str = "suggestion"
    body: str
    enabled: bool = True
    valid_in_diff: bool = True
    line_adjusted: bool = False
    adjust_note: str = ""
    code_snippet: str = ""


class GenerateReviewRequest(BaseModel):
    language: Optional[Literal["en", "zh"]] = None
    tone: Literal["natural", "concise", "thorough"] = "natural"
    extra_instructions: str = ""
    selected_files: Optional[list[str]] = None
    include_existing_comments: bool = True
    include_surrounding_context: bool = True


class GenerateReviewResponse(BaseModel):
    pr_number: int
    head_sha: str
    model: str
    summary: str = ""
    comments: list[ReviewCommentDraft] = Field(default_factory=list)
    raw_warning: str = ""


class SubmitCommentItem(BaseModel):
    path: str
    line: int
    side: Literal["RIGHT", "LEFT"] = "RIGHT"
    body: str


class SubmitReviewRequest(BaseModel):
    commit_id: str
    summary: str = ""
    comments: list[SubmitCommentItem] = Field(default_factory=list)
    dry_run: bool = False


class SubmitReviewResponse(BaseModel):
    dry_run: bool = False
    event: Literal["COMMENT"] = "COMMENT"
    review_id: Optional[int] = None
    html_url: str = ""
    submitted_comment_count: int = 0
    payload_preview: dict = Field(default_factory=dict)
