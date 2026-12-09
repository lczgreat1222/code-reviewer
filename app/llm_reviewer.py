from __future__ import annotations

import json
import re
import uuid
from typing import Any

import httpx

from app.config import AppSettings
from app.diff_parser import (
    build_surrounding_context,
    extract_code_snippet,
    find_nearest_valid_line,
    format_file_diff_for_llm,
)
from app.models import (
    DiffFile,
    GenerateReviewRequest,
    GenerateReviewResponse,
    PRDetail,
    ReviewCommentDraft,
)


class LLMError(Exception):
    def __init__(self, message: str, status_code: int = 500):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


TONE_INSTRUCTIONS = {
    "natural": (
        "风格要求：资深一线开源工程师的自然日常口吻。简短直接（1~3句），"
        "用探讨/提问或建议的方式表达，绝不套模板、不客套、不用 emoji、不写空话。"
    ),
    "concise": (
        "风格要求：极其精简直接，每条意见控制在 1~2 句话以内，直奔问题和改法，零废话。"
    ),
    "thorough": (
        "风格要求：保持真人同事口吻（同样禁用机器人模板和 emoji），但对关键 Bug 或 NPU 性能隐患可以稍微补充一两句原因说明和具体修复思路。"
    ),
}


def _strip_ai_artifacts(text: str) -> str:
    """Clean obvious bot/AI formatting artifacts if a model slips them in."""
    cleaned = (text or "").strip()
    for _ in range(3):
        prev = cleaned
        # Strip common warning emojis at the start of comments
        cleaned = re.sub(r"^[🚨⚠️💡✅❌🔍📌🛠️]+\s*", "", cleaned)
        # Strip leading robot severity tags like [CRITICAL], [Bug], [MAJOR]
        cleaned = re.sub(
            r"^\[(?:CRITICAL|HIGH|MEDIUM|LOW|MAJOR|MINOR|BUG|PERF|SUGGESTION|WARNING|INFO|AI)\]\s*[:：-]?\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = cleaned.strip()
        if cleaned == prev:
            break
    return cleaned


def _extract_json_payload(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    # Try direct JSON first
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    # Extract fenced ```json ... ``` block
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence_match:
        try:
            parsed = json.loads(fence_match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    # Fallback: first '{' to last '}'
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    raise LLMError(f"模型未返回合法 JSON 格式。原始输出前 400 字：{text[:400]}", status_code=502)


def _format_existing_comments(pr: PRDetail, max_chars: int = 4500) -> str:
    if not pr.existing_comments:
        return ""

    lines: list[str] = []
    total = 0
    for c in pr.existing_comments:
        loc = f" ({c.path}:{c.line})" if c.path and c.line else (f" ({c.path})" if c.path else "")
        body_one = re.sub(r"\s+", " ", c.body.strip())
        if len(body_one) > 400:
            body_one = body_one[:400] + "..."
        entry = f"- @{c.user}{loc}: {body_one}"
        if total + len(entry) > max_chars:
            lines.append("...(其余较早评论已省略)")
            break
        lines.append(entry)
        total += len(entry)
    return "\n".join(lines)


def _build_user_prompt(
    pr: PRDetail,
    files_to_review: list[DiffFile],
    req: GenerateReviewRequest,
    settings: AppSettings,
    file_sources: dict[str, str] | None = None,
) -> tuple[str, bool]:
    language = req.language or settings.review_language or "en"
    lang_hint = (
        "请使用自然、地道、简洁的英文撰写检视意见（适合 GitHub 国际开源仓交流）。"
        if language == "en"
        else "请使用自然、简洁的中文撰写检视意见（代码标识符保持英文反引号）。"
    )
    tone_hint = TONE_INSTRUCTIONS.get(req.tone, TONE_INSTRUCTIONS["natural"])

    pr_desc = (pr.body or "").strip()
    if len(pr_desc) > 2500:
        pr_desc = pr_desc[:2500] + "\n...(PR description truncated)"

    history_section = ""
    if req.include_existing_comments and pr.existing_comments:
        formatted_history = _format_existing_comments(pr)
        if formatted_history:
            history_section = f"""
### PR 已有讨论与历史检视意见（务必先阅读，避免重复提出别人已经指出的问题）
{formatted_history}
"""

    diff_blocks: list[str] = []
    total_chars = 0
    truncated_any = False
    sources = file_sources or {}

    # Reserve up to ~35% of budget for surrounding context so diffs always get priority
    context_budget = int(settings.max_diff_chars * 0.35) if req.include_surrounding_context else 0
    diff_budget = settings.max_diff_chars - context_budget
    used_context = 0

    for f in files_to_review:
        block = format_file_diff_for_llm(f)
        if total_chars + len(block) > diff_budget:
            remaining = diff_budget - total_chars
            if remaining > 600:
                diff_blocks.append(block[:remaining] + "\n...(file diff truncated due to length limit)")
            truncated_any = True
            break

        if req.include_surrounding_context and f.filename in sources and used_context < context_budget:
            ctx = build_surrounding_context(f, sources[f.filename])
            if ctx and (used_context + len(ctx) <= context_budget):
                block = f"{block}\n\n{ctx}"
                used_context += len(ctx)

        diff_blocks.append(block)
        total_chars += len(block)

    extra = req.extra_instructions.strip()
    extra_section = f"\n额外检视关注点：{extra}\n" if extra else ""

    prompt = f"""请先阅读 PR 标题、描述与已有讨论，再结合周边上下文与代码 Diff 进行检视：

- PR: #{pr.number} {pr.title}
- 分支: `{pr.head_ref}` -> `{pr.base_ref}`
- 作者: {pr.author}
- 变更规模: {pr.changed_files} files (+{pr.additions} / -{pr.deletions})

### PR 描述
{pr_desc or '(无描述)'}
{history_section}
### 本次要求
- {lang_hint}
- {tone_hint}
- 注意：
  1. Diff 中每行左侧的 `R<行号>` 表示右侧新文件行号（提交时 `side="RIGHT"`, `line=<行号>`），`L<行号>` 表示左侧删除行行号（提交时 `side="LEFT"`, `line=<行号>`）。
  2. `Surrounding Context` 块仅供你理解完整函数/类逻辑、避免误判，**行内意见的 `line` 必须严格落在 Diff 的 `R<行号>` 或 `L<行号>` 范围内**。
  3. 如果某个问题已经在「已有讨论与历史检视意见」里被其他人或 Bot 指出过，**不要重复提出**。{extra_section}

### 代码变更 Diff 与周边上下文
{chr(10).join(diff_blocks)}
"""
    return prompt, truncated_any


def _normalize_endpoint(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise LLMError("未配置 LLM Base URL。", status_code=400)
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def _build_llm_client(settings: AppSettings, timeout: float = 120.0) -> httpx.AsyncClient:
    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout, connect=20.0),
        "follow_redirects": True,
    }
    if settings.llm_bypass_proxy:
        client_kwargs["trust_env"] = False
    elif settings.proxy_url.strip():
        client_kwargs["proxy"] = settings.proxy_url.strip()
        client_kwargs["trust_env"] = False
    else:
        client_kwargs["trust_env"] = True
    return httpx.AsyncClient(**client_kwargs)


async def generate_review_draft(
    settings: AppSettings,
    pr: PRDetail,
    req: GenerateReviewRequest,
    file_sources: dict[str, str] | None = None,
) -> GenerateReviewResponse:
    if not settings.llm_api_key.strip():
        raise LLMError(
            "未配置大模型 API Key，请先点击右上角「设置」配置 OpenAI 兼容接口（Base URL / API Key / Model）。",
            status_code=400,
        )

    file_map = {f.filename: f for f in pr.files}
    if req.selected_files:
        selected = [file_map[name] for name in req.selected_files if name in file_map]
    else:
        selected = [f for f in pr.files if f.patch]

    if not selected:
        return GenerateReviewResponse(
            pr_number=pr.number,
            head_sha=pr.head_sha,
            model=settings.llm_model,
            summary="",
            comments=[],
            raw_warning="该 PR 没有可解析的文本代码 Diff（可能全部是二进制文件或超大变更被 GitHub 省略）。",
        )

    user_prompt, truncated_any = _build_user_prompt(
        pr, selected, req, settings, file_sources=file_sources
    )
    endpoint = _normalize_endpoint(settings.llm_base_url)

    payload: dict[str, Any] = {
        "model": settings.llm_model.strip(),
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
        "messages": [
            {"role": "system", "content": settings.system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }

    headers = {
        "Authorization": f"Bearer {settings.llm_api_key.strip()}",
        "Content-Type": "application/json",
    }

    async with _build_llm_client(settings, timeout=120.0) as client:
        try:
            resp = await client.post(endpoint, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"调用大模型接口失败：{exc}", status_code=502) from exc

    if resp.status_code != 200:
        raise LLMError(
            f"大模型接口返回 HTTP {resp.status_code}：{resp.text[:500]}",
            status_code=502,
        )

    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
    except Exception as exc:
        raise LLMError(f"解析大模型响应结构失败：{exc} | {resp.text[:400]}", status_code=502) from exc

    parsed = _extract_json_payload(content)
    summary = _strip_ai_artifacts(str(parsed.get("summary") or ""))
    raw_comments = parsed.get("comments") or []

    drafts: list[ReviewCommentDraft] = []
    for item in raw_comments:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        body = _strip_ai_artifacts(str(item.get("body") or ""))
        if not path or not body:
            continue

        side = str(item.get("side") or "RIGHT").upper()
        if side not in ("RIGHT", "LEFT"):
            side = "RIGHT"

        try:
            line_num = int(item.get("line", 0))
        except (TypeError, ValueError):
            line_num = 0

        category = str(item.get("category") or "suggestion").lower()

        diff_file = file_map.get(path)
        valid_in_diff = False
        line_adjusted = False
        adjust_note = ""
        snippet = ""

        if diff_file and line_num > 0:
            resolved_line, adjusted = find_nearest_valid_line(diff_file, line_num, side=side)
            if resolved_line is not None:
                valid_in_diff = True
                if adjusted:
                    line_adjusted = True
                    adjust_note = f"原始行号 {line_num} 不在 Diff 中，已自动对齐到最近合法行 {resolved_line}"
                line_num = resolved_line
                snippet = extract_code_snippet(diff_file, line_num, side=side)
            else:
                # Try opposite side as fallback before marking invalid
                other_side = "LEFT" if side == "RIGHT" else "RIGHT"
                alt_line, alt_adj = find_nearest_valid_line(diff_file, line_num, side=other_side)
                if alt_line is not None:
                    side = other_side
                    line_num = alt_line
                    valid_in_diff = True
                    line_adjusted = True
                    adjust_note = f"已自动切换到 {other_side} 侧合法行 {alt_line}"
                    snippet = extract_code_snippet(diff_file, line_num, side=side)
                else:
                    adjust_note = "该行号不在当前 Diff 变更范围内，提交前请手动调整行号或取消勾选"
        else:
            adjust_note = "文件路径或行号不在当前 Diff 变更范围内，请核对后再提交"

        drafts.append(
            ReviewCommentDraft(
                id=uuid.uuid4().hex[:10],
                path=path,
                line=max(line_num, 1),
                side=side,  # type: ignore[arg-type]
                category=category,
                body=body,
                enabled=valid_in_diff,
                valid_in_diff=valid_in_diff,
                line_adjusted=line_adjusted,
                adjust_note=adjust_note,
                code_snippet=snippet,
            )
        )

    warning = ""
    if truncated_any:
        warning = f"该 PR Diff 超过 {settings.max_diff_chars} 字符上限，已截断尾部文件；如需检视其余文件可勾选指定文件后再生成。"

    return GenerateReviewResponse(
        pr_number=pr.number,
        head_sha=pr.head_sha,
        model=settings.llm_model,
        summary=summary,
        comments=drafts,
        raw_warning=warning,
    )


async def test_llm_connection(settings: AppSettings) -> dict[str, Any]:
    if not settings.llm_api_key.strip():
        raise LLMError("未配置大模型 API Key。", status_code=400)

    endpoint = _normalize_endpoint(settings.llm_base_url)
    payload = {
        "model": settings.llm_model.strip(),
        "max_tokens": 16,
        "temperature": 0,
        "messages": [{"role": "user", "content": "Reply with OK only."}],
    }
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key.strip()}",
        "Content-Type": "application/json",
    }
    async with _build_llm_client(settings, timeout=25.0) as client:
        try:
            resp = await client.post(endpoint, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"连接大模型接口失败：{exc}", status_code=502) from exc

    if resp.status_code != 200:
        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}", status_code=502)

    data = resp.json()
    reply = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    return {"ok": True, "model": settings.llm_model, "reply": reply.strip()}


async def humanize_comment(
    settings: AppSettings,
    body: str,
    language: str = "en",
    code_snippet: str = "",
) -> str:
    """Rewrite a single review comment so it reads naturally like a senior human engineer."""
    if not settings.llm_api_key.strip():
        raise LLMError("未配置大模型 API Key。", status_code=400)

    endpoint = _normalize_endpoint(settings.llm_base_url)
    lang_label = "自然简洁的英文" if language == "en" else "自然简洁的中文"
    snippet_part = f"\n相关代码上下文：\n```\n{code_snippet}\n```\n" if code_snippet.strip() else ""

    payload = {
        "model": settings.llm_model.strip(),
        "temperature": 0.4,
        "max_tokens": 400,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是一位资深开源代码维护者。请把用户给你的代码检视意见改写得更像真人同事在 GitHub PR 里的自然随手留言。"
                    "要求：1) 1~3 句话即可，去掉所有客套话、AI 模板标题、emoji 和官腔；"
                    "2) 保留原本的核心技术观点，语气平等、礼貌、直接；"
                    "3) 只输出改写后的评论正文，不要加引号或多余说明。"
                ),
            },
            {
                "role": "user",
                "content": f"请用{lang_label}润色下面这条检视意见：{snippet_part}\n原意见：\n{body}",
            },
        ],
    }
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key.strip()}",
        "Content-Type": "application/json",
    }
    async with _build_llm_client(settings, timeout=45.0) as client:
        try:
            resp = await client.post(endpoint, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"润色请求失败：{exc}", status_code=502) from exc

    if resp.status_code != 200:
        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}", status_code=502)

    data = resp.json()
    text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
    return _strip_ai_artifacts(text)
