# vllm-ascend PR 智能检视审核台

面向 `vllm-project/vllm-ascend`（可配置任意 GitHub 仓库）的半自动 PR 代码检视 Web 审核台。

## 核心特性
- **精准筛选待检视 PR**：默认拉取开启中（Open）、排除 Draft、并按 GitHub 实际最新有效 Review 状态排除已有 `APPROVED` 的 PR；同时标注你是否已检视过当前 commit。
- **真人化检视口吻（去 AI 味）**：内置 `vllm-ascend` 领域 Prompt 与真人化约束（禁用机器人模板、emoji、客套话，1~3 句自然口吻，支持单条意见一键「润色真人口吻」）。
- **Diff 行号自动校验与对齐**：向大模型提供带 `R<行号>` / `L<行号>` 标注的 Diff，并自动校验和对齐合法行号，防止提交时触发 GitHub 422 报错。
- **半自动安全提交（固定 `COMMENT`）**：先本地预览、勾选、自由编辑或手动补充行内意见，支持 Dry-Run 查看完整 JSON 载荷，确认后再以单次打包 `COMMENT` Review 提交到 GitHub，不阻塞合入、不刷屏通知。
- **OpenAI 兼容大模型**：支持自定义 `Base URL / API Key / Model`（适配 OpenAI、DeepSeek、Qwen、内部大模型网关等），支持单独控制大模型是否绕过系统代理。

## 快速启动

```powershell
.\run.ps1
```

启动后在浏览器访问 `http://127.0.0.1:8765`，点击右上角 **⚙ 设置**：
1. 填入你的 GitHub Personal Access Token（需 `public_repo` 权限，用于在公开仓提交 Review）；
2. 填入 OpenAI 兼容大模型的 `Base URL`、`API Key` 和 `Model`，可点击按钮测试连通性；
3. 从左侧选择 PR（或在顶部输入 PR 号直达），点击 **✨ AI 生成检视意见**，审核编辑后点击 **🚀 提交 COMMENT Review**。
