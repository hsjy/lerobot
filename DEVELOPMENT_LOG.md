# 开发日志（DEVELOPMENT_LOG.md）

本文件记录本仓库的本地开发历史。每条记录追加在文件末尾，不删除或改写历史。
代码、注释和 Commit Message 使用英文；本日志使用中文。

## 记录模板

```markdown
## YYYY-MM-DD — 任务名称

- **任务类型**：feat / fix / refactor / docs / chore
- **对应 Commit**：`<commit-id>` 或「未提交」
- **修改文件**：
  - `path/to/file.py` — 修改内容
- **修改原因**：要解决的问题或需求背景
- **技术方案**：关键设计、取舍、替代方案
- **测试方式与结果**：
  - 命令：
  - 结果：通过 / 失败 / 未运行（原因）
- **遗留问题**：
- **下一步计划**：
```

---

## 2026-12-01 — 初始化 AI Agent 项目开发管理机制

- **任务类型**：docs
- **对应 Commit**：未提交（等待用户确认）

- **修改文件**：
  - `AGENTS.md` — 保留原有上游说明，追加「本地 AI Agent 项目开发管理规范」共 10 节：项目简介与总体架构、开发环境与运行方式、核心模块、重要接口/协议/配置文件、代码修改规范、测试与验证要求、Git 规范、标准工作流程、禁止事项、管理文档维护。
  - `DEVELOPMENT_LOG.md` — 新建，记录开发历史与模板。
  - `TODO.md` — 新建，记录待办、已知问题、优先级和状态。
  - `README.md` — 在 Quick Start 之后增补「Local Development」小节，说明本地 `uv` 环境、测试命令、ACT 推理服务入口和管理文档索引；原有内容未删改。

- **修改原因**：
  - 仓库此前只有面向上游贡献者的 `AGENTS.md` / `CONTRIBUTING.md`，缺少本地团队使用的任务流程、Git 提交约定、开发日志和待办清单。
  - 本地新增 `examples/act_server/`（ACT 推理服务）尚未纳入版本管理和文档体系，需要明确其归属、验证方式和后续计划。

- **技术方案**：
  - 先检查仓库结构、`pyproject.toml`、`src/lerobot/` 模块、测试分层、CI 配置和 Git 状态，再基于事实编写文档。
  - 不重写上游文档：`AGENTS.md` 采用追加方式；`README.md` 采用插入小节的局部增补；`CLAUDE.md` 保持为指向 `AGENTS.md` 的软链接。
  - 明确区分「本地管理规范」与「上游贡献规范」，避免与 Hugging Face 上游流程冲突。
  - 将本项目不是 ROS 工程的事实写入文档，用 Python 接口、进程间协议和配置文件对应「Topic / Service」概念。

- **测试方式与结果**：
  - 本次仅修改文档，未修改业务代码，因此**未运行 pytest / E2E / pre-commit 代码检查**。
  - 已执行的验证：`git status`、`git diff --stat`、Markdown 内容与命令校对（人工检查）。
  - 结论：文档变更不影响运行时行为；未进行代码级验证。

- **遗留问题**：
  - 本地 `main` 落后 `origin/main` 58 个提交（快进可用），尚未同步。
  - `examples/act_server/` 为用户未跟踪文件，尚未提交；其 README 提到的 `test_client_protocol.py` 在目录中不存在，smoke test 无法直接执行。
  - 本地开发日志与 TODO 从本次开始建立，之前的历史改动没有记录。

- **下一步计划**：
  1. 由用户确认本次文档改动后，提交 `docs: initialize agent project management docs`。
  2. 决定 `examples/act_server/` 的归属：补充协议测试客户端后提交，或继续保留为本地实验。
  3. 评估是否同步上游 `origin/main`，同步前确认不会影响本地未提交内容。
  4. 为 `examples/act_server/` 增加最小协议回归测试，并验证 CPU/GPU 两种设备路径。

- **相关 Git 状态**：分支 `main`；工作区仅有本次文档修改和原有未跟踪目录 `examples/act_server/`。
