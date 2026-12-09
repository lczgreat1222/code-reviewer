const state = {
  settings: null,
  defaultPrompt: "",
  page: 1,
  prs: [],
  activePrNumber: null,
  activePr: null,
  selectedFiles: new Set(),
  draftComments: [],
  pendingDryRun: false,
};

const $ = (id) => document.getElementById(id);

function showToast(msg, type = "info") {
  const el = $("toast");
  el.textContent = msg;
  el.className = `toast ${type}`;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => el.classList.add("hidden"), 3600);
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  let data = {};
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok) {
    throw new Error(data.detail || `HTTP ${res.status}`);
  }
  return data;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatTime(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    const diffMin = Math.floor((Date.now() - d.getTime()) / 60000);
    if (diffMin < 1) return "刚刚";
    if (diffMin < 60) return `${diffMin} 分钟前`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr} 小时前`;
    const diffDay = Math.floor(diffHr / 24);
    if (diffDay < 14) return `${diffDay} 天前`;
    return d.toISOString().slice(0, 10);
  } catch {
    return iso;
  }
}

/* ---------- Settings ---------- */
async function loadSettings() {
  const res = await api("/api/settings");
  state.settings = res.settings;
  state.defaultPrompt = res.default_system_prompt;
  renderTopBadges();
  $("genLanguage").value = state.settings.review_language || "en";
}

function renderTopBadges() {
  const s = state.settings;
  if (!s) return;
  $("repoBadge").textContent = `${s.github_owner}/${s.github_repo}`;

  const ghPill = $("ghStatusPill");
  if (s.github_token_set) {
    ghPill.textContent = "GitHub Token 已配置";
    ghPill.className = "pill pill-ok";
  } else {
    ghPill.textContent = "GitHub 未配置 Token（只读限流）";
    ghPill.className = "pill pill-warn";
  }

  const llmPill = $("llmStatusPill");
  if (s.llm_api_key_set) {
    llmPill.textContent = `LLM: ${s.llm_model}`;
    llmPill.className = "pill pill-info";
  } else {
    llmPill.textContent = "LLM: 未配置 API Key";
    llmPill.className = "pill pill-warn";
  }
}

function openSettingsModal() {
  const s = state.settings;
  if (!s) return;
  $("cfgGithubOwner").value = s.github_owner || "vllm-project";
  $("cfgGithubRepo").value = s.github_repo || "vllm-ascend";
  $("cfgGithubToken").value = s.github_token || "";
  $("cfgLlmBaseUrl").value = s.llm_base_url || "https://api.openai.com/v1";
  $("cfgLlmApiKey").value = s.llm_api_key || "";
  $("cfgLlmModel").value = s.llm_model || "gpt-4o-mini";
  $("cfgLlmTemp").value = s.llm_temperature ?? 0.2;
  $("cfgLlmMaxTokens").value = s.llm_max_tokens ?? 4096;
  $("cfgProxyUrl").value = s.proxy_url || "";
  $("cfgMaxDiffChars").value = s.max_diff_chars ?? 60000;
  $("cfgLlmBypassProxy").checked = Boolean(s.llm_bypass_proxy);
  $("cfgSystemPrompt").value = s.system_prompt || state.defaultPrompt;
  $("testGithubResult").textContent = "";
  $("testLlmResult").textContent = "";
  $("settingsModal").classList.remove("hidden");
}

function closeSettingsModal() {
  $("settingsModal").classList.add("hidden");
}

async function saveSettingsFromModal() {
  const payload = {
    github_owner: $("cfgGithubOwner").value.trim(),
    github_repo: $("cfgGithubRepo").value.trim(),
    github_token: $("cfgGithubToken").value.trim(),
    llm_base_url: $("cfgLlmBaseUrl").value.trim(),
    llm_api_key: $("cfgLlmApiKey").value.trim(),
    llm_model: $("cfgLlmModel").value.trim(),
    llm_temperature: parseFloat($("cfgLlmTemp").value || "0.2"),
    llm_max_tokens: parseInt($("cfgLlmMaxTokens").value || "4096", 10),
    proxy_url: $("cfgProxyUrl").value.trim(),
    max_diff_chars: parseInt($("cfgMaxDiffChars").value || "60000", 10),
    llm_bypass_proxy: $("cfgLlmBypassProxy").checked,
    system_prompt: $("cfgSystemPrompt").value,
  };
  const res = await api("/api/settings", {
    method: "PUT",
    body: JSON.stringify(payload),
  });
  state.settings = res.settings;
  renderTopBadges();
  closeSettingsModal();
  showToast("配置已保存到本机", "success");
  loadPrList(1);
}

/* ---------- PR List ---------- */
async function loadPrList(page = state.page) {
  state.page = page;
  const container = $("prListContainer");
  container.innerHTML = `<div class="empty-mini">正在拉取 PR 并检测 Approve 状态...</div>`;
  $("refreshPrsBtn").disabled = true;

  try {
    const params = new URLSearchParams({
      page: String(page),
      per_page: "20",
      exclude_draft: String($("excludeDraftChk").checked),
      exclude_approved: String($("excludeApprovedChk").checked),
      search: $("searchInput").value.trim(),
    });
    const res = await api(`/api/prs?${params.toString()}`);
    state.prs = res.items || [];

    if (res.current_user) {
      const rem = res.rate_limit?.remaining ?? "?";
      $("ghStatusPill").textContent = `@${res.current_user} · 配额 ${rem}`;
      $("ghStatusPill").className = "pill pill-ok";
    }

    const filteredInfo = res.filtered_approved_count
      ? `（已过滤 ${res.filtered_approved_count} 个已 Approve）`
      : "";
    $("prListMeta").textContent = `当前页展示 ${state.prs.length} 个待检视 PR${filteredInfo}`;
    $("pageIndicator").textContent = `第 ${state.page} 页`;
    $("prevPageBtn").disabled = state.page <= 1;
    $("nextPageBtn").disabled = res.fetched_open_count < 20;

    renderPrList();
  } catch (err) {
    container.innerHTML = `<div class="empty-mini danger-text">拉取失败：${escapeHtml(err.message)}</div>`;
    showToast(`拉取 PR 失败：${err.message}`, "error");
  } finally {
    $("refreshPrsBtn").disabled = false;
  }
}

function renderPrList() {
  const container = $("prListContainer");
  if (!state.prs.length) {
    container.innerHTML = `<div class="empty-mini">本页没有符合条件的未 Approve PR，可翻页或调整筛选条件。</div>`;
    return;
  }

  container.innerHTML = state.prs
    .map((pr) => {
      const active = pr.number === state.activePrNumber ? "active" : "";
      const badges = [];
      if (pr.draft) badges.push(`<span class="pill pill-muted">Draft</span>`);
      if (pr.is_approved) badges.push(`<span class="pill pill-ok">Approved</span>`);
      if (pr.changes_requested_by?.length) {
        badges.push(`<span class="pill pill-danger">Changes Req</span>`);
      }
      if (pr.reviewed_by_me) {
        badges.push(
          pr.has_new_commits_since_my_review
            ? `<span class="pill pill-warn">你评过·有新提交</span>`
            : `<span class="pill pill-info">你已检视</span>`
        );
      }

      const labelsHtml = (pr.labels || [])
        .slice(0, 4)
        .map((lb) => `<span class="gh-label">${escapeHtml(lb.name)}</span>`)
        .join("");

      return `
        <div class="pr-card ${active}" data-pr="${pr.number}">
          <div class="pr-card-top">
            <span class="pr-num">#${pr.number}</span>
            <div>${badges.join(" ")}</div>
          </div>
          <div class="pr-title">${escapeHtml(pr.title)}</div>
          <div class="pr-card-meta">
            <span>@${escapeHtml(pr.author)}</span>
            <span>·</span>
            <span>更新于 ${formatTime(pr.updated_at)}</span>
            <span>·</span>
            <span>${pr.review_count} reviews</span>
          </div>
          ${labelsHtml ? `<div class="pr-labels">${labelsHtml}</div>` : ""}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".pr-card").forEach((el) => {
    el.addEventListener("click", () => openPrDetail(Number(el.dataset.pr)));
  });
}

/* ---------- PR Detail & Diff ---------- */
async function openPrDetail(prNumber) {
  state.activePrNumber = prNumber;
  renderPrList();

  $("emptyCenterState").classList.add("hidden");
  $("prDetailView").classList.remove("hidden");
  $("diffContainer").innerHTML = `<div class="empty-mini">正在加载 PR #${prNumber} 的代码变更...</div>`;
  $("submitSuccessBanner").classList.add("hidden");
  $("genWarningBanner").classList.add("hidden");
  state.draftComments = [];
  $("reviewSummaryInput").value = "";
  renderDraftComments();

  try {
    const pr = await api(`/api/prs/${prNumber}`);
    state.activePr = pr;
    state.selectedFiles = new Set(pr.files.filter((f) => f.patch).map((f) => f.filename));
    renderPrDetail();
    $("generateBtn").disabled = false;
    $("addManualCommentBtn").disabled = false;
    updateSubmitButtons();
  } catch (err) {
    $("diffContainer").innerHTML = `<div class="empty-mini danger-text">加载失败：${escapeHtml(err.message)}</div>`;
    showToast(`加载 PR #${prNumber} 失败：${err.message}`, "error");
  }
}

function renderPrDetail() {
  const pr = state.activePr;
  if (!pr) return;

  $("detailTitle").textContent = `#${pr.number} ${pr.title}`;
  $("detailGithubLink").href = pr.html_url;

  const approveBadge = pr.is_approved
    ? `<span class="pill pill-ok">已有 Approve (${escapeHtml(pr.approvers.join(", "))})</span>`
    : `<span class="pill pill-warn">尚未 Approve</span>`;
  const draftBadge = pr.draft ? `<span class="pill pill-muted">Draft</span>` : "";

  $("detailMeta").innerHTML = `
    ${approveBadge}
    ${draftBadge}
    <span>作者 <strong>@${escapeHtml(pr.author)}</strong></span>
    <span><code>${escapeHtml(pr.head_ref)}</code> → <code>${escapeHtml(pr.base_ref)}</code></span>
    <span class="diff-stats-add">+${pr.additions}</span>
    <span class="diff-stats-del">-${pr.deletions}</span>
    <span>${pr.changed_files} 个文件</span>
    <span>HEAD <code>${escapeHtml(pr.head_sha.slice(0, 7))}</code></span>
  `;

  $("detailBodyText").textContent = pr.body || "(作者未填写 PR 描述)";

  const historyList = pr.existing_comments || [];
  if (historyList.length > 0) {
    $("detailHistoryBox").classList.remove("hidden");
    $("detailHistorySummary").textContent = `查看已有历史检视与有效讨论 (${historyList.length} 条，AI 生成时将自动避重)`;
    $("detailHistoryText").textContent = historyList
      .map((c) => {
        const loc = c.path && c.line ? ` [${c.path}:${c.line}]` : c.path ? ` [${c.path}]` : "";
        return `@${c.user}${loc}: ${c.body}`;
      })
      .join("\n\n");
  } else {
    $("detailHistoryBox").classList.add("hidden");
    $("detailHistoryText").textContent = "";
  }

  // File selector checkboxes
  const bar = $("fileSelectorBar");
  bar.innerHTML = pr.files
    .map((f, idx) => {
      const checked = state.selectedFiles.has(f.filename) ? "checked" : "";
      const shortName = f.filename.split("/").slice(-2).join("/");
      return `
        <label class="file-chip" title="${escapeHtml(f.filename)}">
          <input type="checkbox" data-file-idx="${idx}" ${checked} />
          <span>${escapeHtml(shortName)}</span>
          <span class="diff-stats-add">+${f.additions}</span>
          <span class="diff-stats-del">-${f.deletions}</span>
        </label>
      `;
    })
    .join("");

  bar.querySelectorAll("input[type=checkbox]").forEach((chk) => {
    chk.addEventListener("change", (e) => {
      const f = pr.files[Number(e.target.dataset.fileIdx)];
      if (e.target.checked) state.selectedFiles.add(f.filename);
      else state.selectedFiles.delete(f.filename);
    });
  });

  renderDiffView();
}

function renderDiffView() {
  const pr = state.activePr;
  if (!pr) return;

  const commentedKeySet = new Set(
    state.draftComments
      .filter((c) => c.enabled)
      .map((c) => `${c.path}::${c.side}::${c.line}`)
  );

  const container = $("diffContainer");
  container.innerHTML = pr.files
    .map((f, fIdx) => {
      let bodyHtml = "";
      if (!f.lines || !f.lines.length) {
        bodyHtml = `<div class="empty-mini">二进制文件或变更过大，GitHub 未返回 patch 文本。</div>`;
      } else {
        const rows = f.lines
          .map((dl) => {
            if (dl.kind === "hunk") {
              return `<tr class="diff-hunk"><td class="diff-ln"></td><td class="diff-ln"></td><td class="diff-act"></td><td class="diff-code">${escapeHtml(dl.content)}</td></tr>`;
            }
            const side = dl.kind === "del" ? "LEFT" : "RIGHT";
            const lineNum = side === "LEFT" ? dl.old_line : dl.new_line;
            const prefix = dl.kind === "add" ? "+" : dl.kind === "del" ? "-" : " ";
            const key = `${f.filename}::${side}::${lineNum}`;
            const hl = commentedKeySet.has(key) ? "diff-has-comment" : "";
            const rowId = `diff-f${fIdx}-${side}-${lineNum}`;

            return `
              <tr id="${rowId}" class="diff-${dl.kind} ${hl}">
                <td class="diff-ln">${dl.old_line ?? ""}</td>
                <td class="diff-ln">${dl.new_line ?? ""}</td>
                <td class="diff-act">
                  <button class="add-line-btn" title="在这一行手动添加检视意见"
                    data-path="${escapeHtml(f.filename)}"
                    data-line="${lineNum}"
                    data-side="${side}">+</button>
                </td>
                <td class="diff-code">${prefix}${escapeHtml(dl.content)}</td>
              </tr>
            `;
          })
          .join("");
        bodyHtml = `<table class="diff-table"><tbody>${rows}</tbody></table>`;
      }

      return `
        <div class="diff-file-card" data-file="${escapeHtml(f.filename)}">
          <div class="diff-file-header">
            <span>${escapeHtml(f.filename)}</span>
            <span>
              <span class="diff-stats-add">+${f.additions}</span>
              <span class="diff-stats-del">-${f.deletions}</span>
            </span>
          </div>
          ${bodyHtml}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".add-line-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      addManualComment(btn.dataset.path, Number(btn.dataset.line), btn.dataset.side);
    });
  });
}

function scrollToDiffLine(path, side, line) {
  if (!state.activePr) return;
  const fIdx = state.activePr.files.findIndex((f) => f.filename === path);
  if (fIdx === -1) return;
  const el = document.getElementById(`diff-f${fIdx}-${side}-${line}`);
  if (el) {
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.style.outline = "2px solid #2f81f7";
    setTimeout(() => (el.style.outline = ""), 1600);
  }
}

/* ---------- AI Generate & Draft Comments ---------- */
async function generateAiReview() {
  if (!state.activePr) return;
  const btn = $("generateBtn");
  btn.disabled = true;
  btn.textContent = "⏳ AI 正在阅读 Diff 并生成真人化意见...";
  $("genWarningBanner").classList.add("hidden");
  $("submitSuccessBanner").classList.add("hidden");

  try {
    const res = await api(`/api/prs/${state.activePr.number}/generate`, {
      method: "POST",
      body: JSON.stringify({
        language: $("genLanguage").value,
        tone: $("genTone").value,
        extra_instructions: $("genExtraInput").value.trim(),
        selected_files: Array.from(state.selectedFiles),
        include_existing_comments: $("includeHistoryChk").checked,
        include_surrounding_context: $("includeContextChk").checked,
      }),
    });

    $("reviewSummaryInput").value = res.summary || "";
    state.draftComments = res.comments || [];

    if (res.raw_warning) {
      $("genWarningBanner").textContent = res.raw_warning;
      $("genWarningBanner").classList.remove("hidden");
    }

    renderDraftComments();
    renderDiffView();
    if (state.draftComments.length === 0) {
      showToast("AI 认为当前代码改动没有明显问题（宁缺毋滥）", "info");
    } else {
      showToast(`已生成 ${state.draftComments.length} 条检视意见，请审核后再提交`, "success");
    }
  } catch (err) {
    showToast(`生成失败：${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "✨ AI 生成检视意见";
  }
}

function validateCommentLocation(comment) {
  if (!state.activePr) return;
  const f = state.activePr.files.find((x) => x.filename === comment.path);
  if (!f) {
    comment.valid_in_diff = false;
    comment.adjust_note = "文件路径不在当前 PR Diff 中";
    return;
  }
  const validLines = comment.side === "LEFT" ? f.valid_left_lines : f.valid_right_lines;
  if (validLines.includes(Number(comment.line))) {
    comment.valid_in_diff = true;
    comment.adjust_note = "";
  } else {
    comment.valid_in_diff = false;
    comment.adjust_note = `行号 ${comment.line} 不在 ${comment.side} 侧 Diff 范围内，GitHub 提交会报 422`;
  }
}

function addManualComment(path = "", line = 1, side = "RIGHT") {
  if (!state.activePr) return;
  const targetFile = path || (state.activePr.files.find((f) => f.valid_right_lines.length)?.filename || "");
  let targetLine = line;
  if (!path && targetFile) {
    const f = state.activePr.files.find((x) => x.filename === targetFile);
    targetLine = f?.valid_right_lines?.[0] || 1;
  }

  const draft = {
    id: `manual_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`,
    path: targetFile,
    line: targetLine,
    side,
    category: "manual",
    body: "",
    enabled: true,
    valid_in_diff: true,
    line_adjusted: false,
    adjust_note: "",
    code_snippet: "",
  };
  validateCommentLocation(draft);
  state.draftComments.push(draft);
  renderDraftComments();
  renderDiffView();

  const lastArea = $("commentsList").querySelector(".comment-card:last-child textarea");
  if (lastArea) lastArea.focus();
}

function renderDraftComments() {
  const list = $("commentsList");
  const enabledCount = state.draftComments.filter((c) => c.enabled).length;
  $("commentsCountLabel").textContent = `行内检视意见 (${enabledCount}/${state.draftComments.length} 已勾选)`;

  if (!state.draftComments.length) {
    list.innerHTML = `<div class="empty-mini">暂无行内意见。点击「AI 生成检视意见」或在 Diff 行号旁点 <code>+</code> 添加。</div>`;
    updateSubmitButtons();
    return;
  }

  const fileOptions = (state.activePr?.files || []).map((f) => f.filename);

  list.innerHTML = state.draftComments
    .map((c, idx) => {
      const catColor =
        c.category === "bug"
          ? "pill-danger"
          : c.category === "perf"
          ? "pill-warn"
          : c.category === "nit"
          ? "pill-muted"
          : "pill-info";

      const cardCls = [
        "comment-card",
        !c.enabled ? "disabled-card" : "",
        !c.valid_in_diff ? "invalid-card" : "",
      ].join(" ");

      const optsHtml = fileOptions
        .map(
          (fn) =>
            `<option value="${escapeHtml(fn)}" ${fn === c.path ? "selected" : ""}>${escapeHtml(fn)}</option>`
        )
        .join("");

      const missingOpt =
        c.path && !fileOptions.includes(c.path)
          ? `<option value="${escapeHtml(c.path)}" selected>${escapeHtml(c.path)} (不在Diff中)</option>`
          : "";

      return `
        <div class="${cardCls}" data-idx="${idx}">
          <div class="comment-card-head">
            <div class="comment-card-left">
              <input type="checkbox" class="cmt-enable" ${c.enabled ? "checked" : ""} />
              <span class="comment-path" title="${escapeHtml(c.path)}">${escapeHtml(c.path.split("/").pop() || c.path)}:${c.line}</span>
            </div>
            <span class="pill ${catColor}" title="仅供本地筛选参考，不会拼进发往 GitHub 的正文">${escapeHtml(c.category)}</span>
          </div>

          <div class="comment-loc-row">
            <select class="cmt-path">${missingOpt}${optsHtml}</select>
            <input type="number" min="1" class="cmt-line" value="${c.line}" title="行号" />
            <select class="cmt-side" title="Diff 侧">
              <option value="RIGHT" ${c.side === "RIGHT" ? "selected" : ""}>RIGHT</option>
              <option value="LEFT" ${c.side === "LEFT" ? "selected" : ""}>LEFT</option>
            </select>
          </div>

          ${c.code_snippet ? `<pre class="comment-snippet">${escapeHtml(c.code_snippet)}</pre>` : ""}
          ${c.adjust_note ? `<div class="comment-note ${c.valid_in_diff ? "" : "err"}">${escapeHtml(c.adjust_note)}</div>` : ""}

          <textarea class="cmt-body" rows="3" placeholder="输入自然、简洁的检视意见...">${escapeHtml(c.body)}</textarea>

          <div class="comment-card-actions">
            <div>
              <button class="btn btn-sm btn-secondary cmt-humanize" title="用大模型将这条评论润色得更像真人同事">🪄 润色真人口吻</button>
              <button class="link-btn cmt-locate">定位代码</button>
            </div>
            <button class="link-btn danger-text cmt-delete">删除</button>
          </div>
        </div>
      `;
    })
    .join("");

  list.querySelectorAll(".comment-card").forEach((card) => {
    const idx = Number(card.dataset.idx);
    const item = state.draftComments[idx];

    card.querySelector(".cmt-enable").addEventListener("change", (e) => {
      item.enabled = e.target.checked;
      renderDraftComments();
      renderDiffView();
    });

    card.querySelector(".cmt-path").addEventListener("change", (e) => {
      item.path = e.target.value;
      validateCommentLocation(item);
      renderDraftComments();
      renderDiffView();
    });

    card.querySelector(".cmt-line").addEventListener("change", (e) => {
      item.line = parseInt(e.target.value || "1", 10);
      validateCommentLocation(item);
      renderDraftComments();
      renderDiffView();
    });

    card.querySelector(".cmt-side").addEventListener("change", (e) => {
      item.side = e.target.value;
      validateCommentLocation(item);
      renderDraftComments();
      renderDiffView();
    });

    card.querySelector(".cmt-body").addEventListener("input", (e) => {
      item.body = e.target.value;
      updateSubmitButtons();
    });

    card.querySelector(".cmt-locate").addEventListener("click", () => {
      scrollToDiffLine(item.path, item.side, item.line);
    });

    card.querySelector(".cmt-delete").addEventListener("click", () => {
      state.draftComments.splice(idx, 1);
      renderDraftComments();
      renderDiffView();
    });

    card.querySelector(".cmt-humanize").addEventListener("click", async (e) => {
      if (!item.body.trim()) return;
      const btn = e.target;
      btn.disabled = true;
      btn.textContent = "润色中...";
      try {
        const res = await api("/api/comments/humanize", {
          method: "POST",
          body: JSON.stringify({
            body: item.body,
            language: $("genLanguage").value,
            code_snippet: item.code_snippet || "",
          }),
        });
        item.body = res.body;
        renderDraftComments();
        showToast("已润色为更自然的口吻", "success");
      } catch (err) {
        showToast(`润色失败：${err.message}`, "error");
        btn.disabled = false;
        btn.textContent = "🪄 润色真人口吻";
      }
    });
  });

  updateSubmitButtons();
}

function getReadySubmitPayload() {
  const comments = state.draftComments
    .filter((c) => c.enabled && c.body.trim())
    .map((c) => ({
      path: c.path.trim(),
      line: Number(c.line),
      side: c.side,
      body: c.body.trim(),
    }));
  const summary = $("reviewSummaryInput").value.trim();
  return {
    commit_id: state.activePr?.head_sha || "",
    summary,
    comments,
  };
}

function updateSubmitButtons() {
  const hasPr = Boolean(state.activePr);
  const payload = getReadySubmitPayload();
  const hasContent = payload.comments.length > 0 || Boolean(payload.summary);
  const invalidEnabled = state.draftComments.some((c) => c.enabled && !c.valid_in_diff);

  $("dryRunBtn").disabled = !hasPr || !hasContent;
  $("submitReviewBtn").disabled = !hasPr || !hasContent || invalidEnabled;
  $("submitReviewBtn").textContent = invalidEnabled
    ? "⚠ 存在非法行号，请先修正"
    : `🚀 提交 COMMENT Review (${payload.comments.length} 条)`;
}

/* ---------- Dry-run & Submit ---------- */
async function openSubmitPreview(isDryRun) {
  if (!state.activePr) return;
  const payload = getReadySubmitPayload();
  try {
    const res = await api(`/api/prs/${state.activePr.number}/submit`, {
      method: "POST",
      body: JSON.stringify({ ...payload, dry_run: true }),
    });
    state.pendingDryRun = isDryRun;
    $("confirmModalTitle").textContent = isDryRun
      ? `Dry-Run 预览：PR #${state.activePr.number}`
      : `确认向 PR #${state.activePr.number} 提交 COMMENT Review`;
    $("confirmModalDesc").textContent = isDryRun
      ? "以下为即将发送给 GitHub API 的完整 JSON 载荷（当前仅预览，尚未提交）："
      : `将向 ${state.settings.github_owner}/${state.settings.github_repo}#${state.activePr.number} 提交 1 次打包 Review（event 固定为 COMMENT，共 ${payload.comments.length} 条行内意见）。请确认正文自然无误：`;
    $("confirmPayloadPre").textContent = JSON.stringify(res.payload_preview, null, 2);
    $("executeSubmitBtn").classList.toggle("hidden", isDryRun);
    $("confirmModal").classList.remove("hidden");
  } catch (err) {
    showToast(`构建预览失败：${err.message}`, "error");
  }
}

async function executeSubmitToGitHub() {
  if (!state.activePr) return;
  const btn = $("executeSubmitBtn");
  btn.disabled = true;
  btn.textContent = "正在提交到 GitHub...";

  try {
    const payload = getReadySubmitPayload();
    const res = await api(`/api/prs/${state.activePr.number}/submit`, {
      method: "POST",
      body: JSON.stringify({ ...payload, dry_run: false }),
    });
    $("confirmModal").classList.add("hidden");

    const banner = $("submitSuccessBanner");
    const linkHtml = res.html_url
      ? ` <a href="${escapeHtml(res.html_url)}" target="_blank" rel="noopener">在 GitHub 查看这次 Review ↗</a>`
      : "";
    banner.innerHTML = `✅ 已成功提交 COMMENT Review（包含 ${res.submitted_comment_count} 条行内意见）！${linkHtml}`;
    banner.classList.remove("hidden");
    showToast("提交成功！", "success");
    loadPrList(state.page);
  } catch (err) {
    showToast(`提交失败：${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "确认提交到 GitHub（COMMENT）";
  }
}

/* ---------- Events ---------- */
function bindEvents() {
  $("openSettingsBtn").addEventListener("click", openSettingsModal);
  $("closeSettingsBtn").addEventListener("click", closeSettingsModal);
  $("cancelSettingsBtn").addEventListener("click", closeSettingsModal);
  $("saveSettingsBtn").addEventListener("click", saveSettingsFromModal);
  $("resetPromptBtn").addEventListener("click", () => {
    $("cfgSystemPrompt").value = state.defaultPrompt;
    showToast("已恢复默认真人化 Prompt（记得点击保存）");
  });

  $("testGithubBtn").addEventListener("click", async () => {
    $("testGithubResult").textContent = "检测中...";
    try {
      await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          github_owner: $("cfgGithubOwner").value.trim(),
          github_repo: $("cfgGithubRepo").value.trim(),
          github_token: $("cfgGithubToken").value.trim(),
          proxy_url: $("cfgProxyUrl").value.trim(),
        }),
      });
      const me = await api("/api/github/me");
      if (me.authenticated) {
        $("testGithubResult").textContent = `✅ 已登录 @${me.login}（剩余配额 ${me.rate_limit?.remaining ?? "?"}）`;
      } else {
        $("testGithubResult").textContent = "未填写 Token（仅公开只读）";
      }
    } catch (err) {
      $("testGithubResult").textContent = `❌ ${err.message}`;
    }
  });

  $("testLlmBtn").addEventListener("click", async () => {
    $("testLlmResult").textContent = "检测中...";
    try {
      await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({
          llm_base_url: $("cfgLlmBaseUrl").value.trim(),
          llm_api_key: $("cfgLlmApiKey").value.trim(),
          llm_model: $("cfgLlmModel").value.trim(),
          proxy_url: $("cfgProxyUrl").value.trim(),
          llm_bypass_proxy: $("cfgLlmBypassProxy").checked,
        }),
      });
      const res = await api("/api/llm/test", { method: "POST" });
      $("testLlmResult").textContent = `✅ 连通成功（${res.model} -> ${res.reply}）`;
    } catch (err) {
      $("testLlmResult").textContent = `❌ ${err.message}`;
    }
  });

  $("refreshPrsBtn").addEventListener("click", () => loadPrList(1));
  $("excludeDraftChk").addEventListener("change", () => loadPrList(1));
  $("excludeApprovedChk").addEventListener("change", () => loadPrList(1));
  $("searchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadPrList(1);
  });
  $("prevPageBtn").addEventListener("click", () => loadPrList(Math.max(1, state.page - 1)));
  $("nextPageBtn").addEventListener("click", () => loadPrList(state.page + 1));

  $("jumpPrBtn").addEventListener("click", () => {
    const num = parseInt($("jumpPrInput").value, 10);
    if (num > 0) openPrDetail(num);
  });
  $("jumpPrInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("jumpPrBtn").click();
  });

  $("generateBtn").addEventListener("click", generateAiReview);
  $("addManualCommentBtn").addEventListener("click", () => addManualComment());
  $("reviewSummaryInput").addEventListener("input", updateSubmitButtons);

  $("selectAllCommentsBtn").addEventListener("click", () => {
    state.draftComments.forEach((c) => {
      if (c.valid_in_diff) c.enabled = true;
    });
    renderDraftComments();
    renderDiffView();
  });
  $("deselectAllCommentsBtn").addEventListener("click", () => {
    state.draftComments.forEach((c) => (c.enabled = false));
    renderDraftComments();
    renderDiffView();
  });
  $("clearCommentsBtn").addEventListener("click", () => {
    state.draftComments = [];
    renderDraftComments();
    renderDiffView();
  });

  $("dryRunBtn").addEventListener("click", () => openSubmitPreview(true));
  $("submitReviewBtn").addEventListener("click", () => openSubmitPreview(false));
  $("closeConfirmBtn").addEventListener("click", () => $("confirmModal").classList.add("hidden"));
  $("cancelConfirmBtn").addEventListener("click", () => $("confirmModal").classList.add("hidden"));
  $("executeSubmitBtn").addEventListener("click", executeSubmitToGitHub);
}

/* ---------- Boot ---------- */
(async function init() {
  bindEvents();
  try {
    await loadSettings();
    await loadPrList(1);
  } catch (err) {
    showToast(`初始化失败：${err.message}`, "error");
  }
})();
