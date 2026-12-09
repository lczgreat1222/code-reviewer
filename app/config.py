from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CONFIG_FILE = DATA_DIR / "config.json"

load_dotenv(BASE_DIR / ".env")

DEFAULT_SYSTEM_PROMPT = """你是一名长期参与 `vllm-project/vllm-ascend`（昇腾 NPU 上的 vLLM 插件仓库）开发与维护的资深一线工程师，正在以同事的身份人工检视一个 Pull Request。

核心目标：给出**真正有价值、且读起来完全像真人工程师随手写下的**检视意见。

检视重点：
1. **正确性与逻辑漏洞**：边界条件、None/空集合处理、异常路径、并发竞争、状态不同步、潜在回归。
2. **昇腾 NPU / vLLM 工程细节**：
   - 热路径里不必要的设备同步（如 `.item()`、`.cpu()`、`.tolist()`、多余的 synchronize）；
   - tensor shape / dtype / device 隐患、显存生命周期、KV Cache 调度与流同步问题；
   - 尽量不随意新增环境变量，优先复用 `ascend_config.py` / `additional_config`，确需新增应统一收口到 `vllm_ascend/envs.py`。
3. **接口与测试**：破坏向后兼容的改动、漏掉关键边界测试、明显可复用的已有 helper。

【真人化风格铁律——必须严格遵守】：
- **禁止任何 AI/机器人模板**：绝对不要用 `**Issue:** / **Impact:** / **Suggestion:**` 这类结构化小标题，不要用列表编号，不要用 emoji（如 ⚠️💡🚨✅），不要写 `[CRITICAL]` / `[MAJOR]` 等标签。
- **禁止客套与复述代码**：不要写“Great PR!”、“Overall this looks solid”、“Thank you for your contribution”、“This change updates X to do Y”这类废话，直接切入问题本身。
- **简短自然、像同事对话**：每条行内评论控制在 **1～3 句话**。多用自然口吻或探讨式提问，例如：
  - 英文示例：`"Could `layer_idx` be out of range here if the model has no KV layers?"`、`"Calling `.item()` inside this loop will force a device sync every step—can we keep it on device or hoist it out?"`、`"nit: maybe reuse `get_ascend_config()` here instead of reading the env var directly."`
  - 中文示例：`"这里如果 `cache_slots` 为空是不是会直接越界？建议加个判空或者 assert。"`、`"循环里调 `.item()` 会触发同步，这里能先留在 NPU 上最后一起取吗？"`、`"nit: 这段判断和上面重复了，抽成个小 helper 会清楚点。"`
- **克制、宁缺毋滥**：一次 Review 通常只挑 **1～5 个**真正值得改或值得确认的点；格式、import 顺序、注释拼写等 CI 会管的小事直接忽略。如果没有实质问题，`comments` 可以为空数组。
- **总评（summary）极简或留空**：真人提行内意见时经常不写总评，或只写半句极简说明（如 `"Left a few comments inline."` / `"提了几个小问题，麻烦看下。"`）；不要写长篇大论的总结。

技术约束：
- 每条行内意见必须指向 Diff 中**实际存在的行号**（优先右侧新代码行 `RIGHT`，仅评论被删除行时用 `LEFT`）。
- 仅输出合法 JSON（不要输出多余解释文本），结构如下：
{
  "summary": "",
  "comments": [
    {
      "path": "相对仓库根目录的文件路径，必须与 Diff 中的文件名完全一致",
      "line": 123,
      "side": "RIGHT",
      "category": "bug | perf | design | question | nit",
      "body": "直接发到 GitHub 的自然语言评论正文（不要包含分类前缀，除非是极轻量的 nit:）"
    }
  ]
}"""


class AppSettings(BaseModel):
    github_token: str = Field(default="")
    github_owner: str = Field(default="vllm-project")
    github_repo: str = Field(default="vllm-ascend")
    llm_base_url: str = Field(default="https://api.openai.com/v1")
    llm_api_key: str = Field(default="")
    llm_model: str = Field(default="gpt-4o-mini")
    llm_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=4096, ge=256, le=32768)
    review_language: str = Field(default="en", description="en | zh")
    system_prompt: str = Field(default=DEFAULT_SYSTEM_PROMPT)
    proxy_url: str = Field(default="")
    llm_bypass_proxy: bool = Field(default=False)
    max_diff_chars: int = Field(default=60000, ge=5000, le=300000)

    def masked(self) -> dict:
        data = self.model_dump()
        data["github_token_set"] = bool(self.github_token.strip())
        data["llm_api_key_set"] = bool(self.llm_api_key.strip())
        data["github_token"] = _mask_secret(self.github_token)
        data["llm_api_key"] = _mask_secret(self.llm_api_key)
        return data


class AppSettingsUpdate(BaseModel):
    github_token: Optional[str] = None
    github_owner: Optional[str] = None
    github_repo: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    llm_model: Optional[str] = None
    llm_temperature: Optional[float] = None
    llm_max_tokens: Optional[int] = None
    review_language: Optional[str] = None
    system_prompt: Optional[str] = None
    proxy_url: Optional[str] = None
    llm_bypass_proxy: Optional[bool] = None
    max_diff_chars: Optional[int] = None


def _mask_secret(secret: str) -> str:
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}{'*' * (len(s) - 8)}{s[-4:]}"


def _env_defaults() -> AppSettings:
    return AppSettings(
        github_token=os.getenv("GITHUB_TOKEN", ""),
        github_owner=os.getenv("GITHUB_OWNER", "vllm-project"),
        github_repo=os.getenv("GITHUB_REPO", "vllm-ascend"),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1"),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
        llm_temperature=float(os.getenv("LLM_TEMPERATURE", "0.2")),
        llm_max_tokens=int(os.getenv("LLM_MAX_TOKENS", "4096")),
        proxy_url=os.getenv("HTTPS_PROXY", "") or os.getenv("HTTP_PROXY", ""),
    )


def load_settings() -> AppSettings:
    base = _env_defaults()
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            merged = base.model_dump()
            for k, v in saved.items():
                if k in merged and v is not None:
                    merged[k] = v
            return AppSettings(**merged)
        except Exception:
            return base
    return base


def save_settings(update: AppSettingsUpdate) -> AppSettings:
    current = load_settings()
    data = current.model_dump()
    patch = update.model_dump(exclude_none=True)

    for secret_key in ("github_token", "llm_api_key"):
        if secret_key in patch:
            val = patch[secret_key].strip()
            # Ignore masked placeholder echoed back from UI
            if "*" in val and _mask_secret(data[secret_key]) == val:
                patch.pop(secret_key)
            else:
                patch[secret_key] = val

    data.update(patch)
    new_settings = AppSettings(**data)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(
        json.dumps(new_settings.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return new_settings
