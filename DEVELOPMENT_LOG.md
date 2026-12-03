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
- **对应 Commit**：`4211ec151`（`init agent and add lerobot server.`）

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

---

## 2026-12-01 — 新增键盘切换 ACT 服务端

- **任务类型**：feat
- **对应 Commit**：未提交（等待用户确认）

- **修改文件**：
  - `examples/act_server/lerobot_act_server_switch.py` — 新建。复用 `lerobot_act_server.py` 的 `ACTEngine`、`recv_msg`、`send_msg` 和 socket 协议；新增键盘切换、懒加载 LRU 缓存、契约校验和服务端生命周期管理。
  - `examples/act_server/README.md` — 增加「Keyboard checkpoint switching」章节：默认发现规则、键位、运行命令、`--bindings`/`--default_key`/`--cache_size`/`--list_bindings`、TTY 要求和协议行为。
  - `TODO.md` — 将 `examples/act_server/` 归属标记为已完成；新增真实权重验证和键盘切换完成项。
  - `DEVELOPMENT_LOG.md` — 修正上一条记录的 Commit ID，并追加本记录。

- **修改原因**：
  - 需要在 6 个分任务 ACT 权重之间快速切换，用于真实机器人分阶段执行与调试。
  - 原有 `--stage_ckpts` 是启动时静态配置，无法在运行中用键盘即时切换。
  - `outputs/20261129/part` 下每个任务只应使用 `checkpoints/last`，避免把中间步数全部注册。

- **技术方案**：
  - 默认只发现 `<ckpt_root>/*/checkpoints/last/pretrained_model`，按任务名排序映射到 `1`-`6`；`last` 为软链接时解析到真实步数目录。
  - `SwitchableEnginePool`：`OrderedDict` 实现 LRU；默认 `cache_size=3`，0 表示不限制；加载新模型在推理锁之外进行，旧模型继续服务；切换在锁内原子生效。
  - 推理期间持有池锁，避免切换/淘汰发生在请求中途；所有 checkpoint 必须满足相同的相机、state、action、chunk 契约，否则拒绝切换并保留当前模型。
  - 键盘线程使用 `termios` cbreak + `select` 读取单键：`1`-`6` 切换，`?` 菜单，`l` 状态，`q` 退出；非 TTY 时禁用并提示。
  - socket 协议与原服务完全一致；`request_chunk.stage` 被忽略，键盘选中的 checkpoint 为唯一权威，响应中的 `stage` 返回当前任务名。
  - 支持 `--bindings "key=task_or_path"` 显式映射、`--default_key` 启动模型、`--list_bindings` 仅打印映射。

- **测试方式与结果**：
  - `uvx ruff format` + `uvx ruff check examples/act_server/lerobot_act_server_switch.py`：通过。
  - `py_compile`：通过（使用 `PYTHONPYCACHEPREFIX=/tmp`，避免写入 root 所有的 `examples/act_server/__pycache__`）。
  - `--list_bindings`：正确解析 6 个任务，均指向 `030000`。
  - `/tmp/test_switch_logic.py`：用假引擎验证默认加载、切换、LRU 淘汰（1→2→3→1）、推理返回 `(100,7)`、`l`/`?`/未知键/`q` 按键处理、Unix socket 的 `hello`/`ping`/`request_chunk` 协议：全部通过。
  - `/tmp/test_switch_edges.py`：验证契约不一致时拒绝切换且保留当前模型，非法/重复/保留键映射被拒绝：通过。
  - **未验证**：本机 `.venv` 为 Python 3.14，项目要求 3.12+，现有 `PreTrainedConfig.from_pretrained` 在该解释器下触发 draccus/argparse 的 `Dict|None is not callable` 错误，因此未在本机加载真实 ACT 权重。用户已说明目标环境正常，需在目标 3.12/3.13 GPU 环境做一次真实权重冒烟。

- **遗留问题**：
  - 真实权重加载、键盘切换和 ACT 推理尚未在本机验证（原因同上）。
  - `examples/act_server/README.md` 引用的 `test_client_protocol.py` 仍不存在。
  - 键盘切换脚本没有纳入 CI，依赖手工验证。

- **下一步计划**：
  1. 在目标 GPU 环境运行 `--list_bindings` 和实际服务，按 `1`-`6` 切换并确认 `stage` 与推理延迟。
  2. 补充 `test_client_protocol.py`，覆盖 `hello`、`ping`、`request_chunk` 和切换后的 `stage`。
  3. 验证 `--cache_size 3` 下的显存峰值和切换耗时。
  4. 验证通过后提交，建议信息：`feat: add keyboard-switchable ACT inference server`。

- **相关 Git 状态**：分支 `develop`；新增脚本与文档修改尚未提交。

## 2026-12-02 — 键盘切换接入餐盘状态门控

- **任务类型**：feat
- **对应 Commit**：未提交

- **任务**：按视觉状态限制 ACT 服务的手工模型切换：餐盘为空/无盘时禁止进入 `pick_from_home`、`pick_from_feeding`；后者同时自动回位。

- **修改文件**：
  - `examples/act_server/meal_gate.py`（新增）：查询视觉服务 `/state`，按 label 规则给出放行/拒绝/自动回位决策。
  - `examples/act_server/lerobot_act_server_switch.py`：键盘处理前调用门控；新增 `--meal_gate_*` 参数；启动默认检查点若被拒则改载回位检查点。
  - `examples/act_server/README.md`：新增 "Meal-state gate" 章节（规则、参数、输出示例）。
  - `tests/test_meal_gate.py`（新增）：15 项纯逻辑测试。
  - `TODO.md`：新增 T-007/T-008、F-004/F-005。

- **原因**：操作员在餐盘为空或无盘时误按 `2`/`3` 会让机械臂执行抓取/喂食策略；需要按视觉状态阻断，并在 `pick_from_feeding` 被拒时自动回到安全姿态。

- **方案**：
  1. 门控走 HTTP 而非 ROS：服务在 GPU 容器内，无 rclpy；视觉服务已提供 `GET /state`，两个容器共享宿主网络。
  2. 规则表用紧凑策略串表达：`label=require_food[+require_plate][+return:<label>];...`，默认
     `pick_from_home=require_food;pick_from_feeding=require_food+return:return_from_feeding`。
  3. 安全默认 fail-closed（视觉服务不可用时拒绝），可用 `--meal_gate_fail_open` 改为放行。
  4. 新鲜度使用视觉服务新增的 `served_at`（服务端打点），而不是调用方传入的 `stamp`；状态超过 `--meal_gate_max_age` 视为无新鲜观测并拒绝。
  5. 启动阶段若默认检查点被拒：优先按规则的 `return:`，否则取第一个 `return_*` 检查点；都没有时告警并保持原默认。

- **测试方式与结果**：
  - `tests/test_meal_gate.py`：15 项通过（策略解析、放行/拒绝、无盘/空盘文案、自动回位标签、服务不可用 fail-closed/fail-open、过期、未稳定、禁用、`served_at` 优先于 `stamp`、真实 HTTP 解析）。
  - `py_compile` 两个脚本：通过。
  - `--list_bindings`：6 个检查点仍正确解析为 `1 feed_to_mouth … 6 return_from_random`。
  - 真实 HTTP 两态验证（临时起 v2 视觉服务）：
    - 无新鲜帧/无盘：`pick_from_home` 拒绝（没有餐盘/状态过期），`pick_from_feeding` 拒绝且携带 `return_from_feeding`；
    - 送入 6 帧有食物画面后：两个 label 均放行，`return_*` 不受门控。
  - **未验证**：真实 ACT 权重加载 + 键盘 TTY 下的完整切换/回位动作（本机 venv 无 pytest，且 GPU 环境为容器内 conda 环境）；`ruff` 未运行（`.venv` 未安装）。

- **遗留问题**：
  - 门控只发生在"切换瞬间"，推理过程中食物被拿走不会自动停机（已记录 F-004）。
  - 视觉服务必须持续有帧，否则 `served_at` 过期会一律拒绝；这是有意设计，需在现场说明。

- **下一步计划**：
  1. 在目标 GPU 环境用真实权重 + `docker exec -it` 验证按键 `2`/`3` 的拒绝与自动回位。
  2. 视需要实现 F-004（推理中周期门控）。
  3. 补一个 `test_client_protocol.py`（原 T-002），覆盖门控下的协议行为。

- **相关 Git 状态**：分支 `develop`；新增 `meal_gate.py`、`tests/test_meal_gate.py`，修改切换脚本/README/TODO，均未提交。

---

## 2026-12-02 — 默认启动权重改为 pick_from_home

- **任务类型**：fix
- **对应 Commit**：未提交

- **修改文件**：
  - `examples/act_server/lerobot_act_server_switch.py` — 新增 `DEFAULT_START_LABEL = "pick_from_home"` 和 `resolve_default_key()`；默认启动按任务标签选择 `pick_from_home`（当前对应 key `3`），不再使用排序后的第一个 binding；`--default_key` 同时接受 key 或 task label。
  - `examples/act_server/README.md` — 更新 `--default_key` 说明。

- **修改原因**：
  - bindings 按任务文件夹名字典序分配，`feed_to_mouth` 排在第一位，原来的 `bindings[0].key` 让服务默认加载喂食权重；实际应从归位位置开始，默认加载 `pick_from_home`。

- **技术方案**：
  - 默认值按 label 解析，而不是硬编码 `"3"`，这样任务排序或自定义 `--bindings` 变化时仍然稳定。
  - 没有 `pick_from_home` 时回退到第一个 binding；`--default_key 3` 和 `--default_key pick_from_home` 都可用。
  - 启动时 `MealGate` / `GripperGate` 仍会检查默认 checkpoint；无食物或夹爪条件不满足时按现有逻辑改载回位检查点。

- **测试方式与结果**：
  - `--list_bindings`：仍为 `1 feed_to_mouth … 3 pick_from_home … 6 return_from_random`。
  - 直接调用 `resolve_default_key()`：默认返回 `3`；`"1"` 返回 `1`；`"feed_to_mouth"` 返回 `1`；`"PICK_FROM_HOME"` 返回 `3`；非法值被拒绝；自定义 bindings 不含 `pick_from_home` 时回退第一个。
  - `py_compile`：通过。
  - `ruff check`：本次新增代码无报错；文件第 700 行有一条来自当前未提交夹爪门控 WIP 的 `SIM105`，未改动。
  - **未验证**：真实 ACT 权重启动加载（本机未加载 198MB checkpoint）。

- **遗留问题**：
  - 工作区存在用户未提交的夹爪门控改动（`meal_gate.py`、`tests/test_gripper_gate.py` 等），本条只记录默认启动权重修改。

- **下一步计划**：
  1. 在目标 GPU 环境确认启动日志为 `default [3] pick_from_home`，且无食物时按门控回位。
  2. 与夹爪门控改动一起验证后再提交。

- **相关 Git 状态**：分支 `develop`；`lerobot_act_server_switch.py`、`README.md` 已修改，未提交。

---

## 2026-12-03 — 请求日志聚合，避免终端刷屏

- **任务类型**：fix
- **对应 Commit**：未提交

- **修改文件**：
  - `examples/act_server/lerobot_act_server_switch.py` — 新增 `RequestLogger`；`request_chunk` 不再默认逐请求打印，改为阶段切换事件 + 慢请求告警 + 周期 `[metrics]` 汇总；新增 `--request_log` / `--request_log_interval` / `--slow_request_ms`。
  - `examples/act_server/README.md` — 新增 “Terminal request logging” 章节和输出示例。
  - `TODO.md` / `DEVELOPMENT_LOG.md` — 记录本次修改。

- **修改原因**：
  - 30Hz 下每请求一行会持续刷屏，阶段切换、门控拒绝、权重加载等关键事件被掩盖，现场难以判断当前状态。

- **技术方案**：
  - `--request_log summary`（默认）：只打印 `[stage]` 阶段变化、`[slow]` 超阈值请求，以及每 `--request_log_interval` 秒一行的 `[metrics]`（n、rate、p50、p95、last）。默认间隔 3 秒、慢请求阈值 90ms。
  - `--request_log all`：保留原来的每请求 `[server] req=...` 行，便于调试。
  - `--request_log off`：不打印请求指标，但阶段变化仍打印。
  - 阶段切换、门控、模型加载、错误日志不受该开关影响，始终打印。
  - 指标使用最近 512 个延迟样本计算 p50/p95，按时间窗口汇总，避免按帧计算。

- **测试方式与结果**：
  - 捕获 stdout 验证三种模式：
    - `summary`：出现 `[stage]`、`[slow]`、`[metrics]`，不出现每请求 `[server] req=`；
    - `all`：保留 `[server] req=1 stage=... chunk=(100, 7) infer=...`；
    - `off`：只有阶段变化，无请求/指标行。
  - `py_compile`：通过。
  - `ruff check`：本次新增代码无报错；文件第 788 行仍有未提交夹爪门控 WIP 的 `SIM105`，未改动。
  - **未验证**：目标 GPU 环境真实 30Hz 请求下的输出效果。

- **遗留问题**：
  - 当前工作区仍有未提交的夹爪门控相关改动。
  - `SIM105` 属于夹爪门控 WIP，未处理。

- **下一步计划**：
  1. 在目标环境确认默认 `summary` 模式下阶段切换可见、`[metrics]` 频率合适。
  2. 默认间隔 3 秒、慢请求阈值 90ms；如仍太频繁，可调 `--request_log_interval`。
  3. 与夹爪门控 WIP 一并验证后再提交。

- **相关 Git 状态**：分支 `develop`；`lerobot_act_server_switch.py`、`README.md`、`TODO.md`、`DEVELOPMENT_LOG.md` 已修改，未提交。

---

## 2026-12-03 — 增加阶段入口前置条件，阻止非法入口

- **任务类型**：fix
- **对应 Commit**：未提交

- **修改文件**：
  - `examples/act_server/meal_gate.py` — 新增 `DEFAULT_ENTRY_POLICY`、`DEFAULT_FORBIDDEN_TRANSITIONS`、`parse_entry()`、`parse_forbidden()`、`TransitionGuard.entry` / `.forbidden`；`can_switch()` 增加入口检查和非法转移检查。
  - `examples/act_server/lerobot_act_server_switch.py` — 新增 `--gripper_entry`、`--forbid_transitions`；启动日志打印 entry/forbid 规则；拒绝日志不再重复打印夹爪信息。
  - `examples/act_server/README.md` — 更新门控层级表、默认值和入口/非法转移说明。
  - `tests/test_gripper_gate.py` — 新增非法转移、return 后闭合进入 `pick_from_feeding`、open→feed 拒绝、默认 entry/forbidden 解析测试。
  - `TODO.md` / `DEVELOPMENT_LOG.md` — 记录本次修改。

- **修改原因**：
  - 从 `pick_from_home` 的闭合完成态直接切到 `pick_from_feeding` 时，目标阶段的“先张开再闭合”武装条件可能永远无法满足，导致当前阶段永远未完成，所有非逃生切换被拒绝。
  - 根因不是武装机制，而是允许了一个非法转移。现场 return 后夹爪停在闭合，因此 `pick_from_home` 入口设为 closed；`pick_from_feeding` 入口设为 open，只允许从张开状态继续喂，return 后闭合时需要先张开。

- **技术方案**：
  - 默认入口规则：`pick_from_home=closed;pick_from_feeding=open;feed_to_mouth=closed`。
  - `pick_from_home` 从 return 后的闭合状态进入；`pick_from_feeding` 要求夹爪张开（通常来自 `feed_to_mouth` 完成，或操作员先张开“继续喂”）；`feed_to_mouth` 要求持物闭合。
  - return 后夹爪闭合时，`pick_from_feeding` 会被入口条件拒绝；这是该配置的明确取舍，需要先张开或使用逃生/调整 `--gripper_entry`。
  - 非法转移机制已实现但**默认关闭**（`DEFAULT_FORBIDDEN_TRANSITIONS = ""`），用于先单独验证入口规则；需要时用 `--forbid_transitions "pick_from_home->pick_from_feeding"` 启用。
  - `can_switch(target)` 顺序：逃生 → 非法转移 → 当前阶段完成 → 目标入口 → MealGate 准入。
  - 入口检查要求目标状态 `open_stable` / `closed_stable`；夹爪 qpos 过期或不新鲜时跳过入口检查（启动阶段没有 qpos，不能误拒）。
  - `--gripper_entry ""` 可关闭入口检查；`--forbid_transitions ""` 可关闭非法转移检查；`return_from_random` 逃生仍绕过所有层。
  - 拒绝日志改为只打印一次夹爪描述；只有 MealGate 拒绝且快照存在时才额外打印餐盘状态。

- **测试方式与结果**：
  - 运行 `tests/test_gripper_gate.py` 全部 25 项：25 passed，0 failed。
  - 新增 7 项：
    - 默认 forbidden 为空时，`pick_from_home` 闭合完成态 → `pick_from_feeding` **由入口规则单独拒绝**；
    - 显式启用 forbidden 时，同一路径由非法转移规则拒绝；
    - return 后夹爪闭合 → `pick_from_feeding` 因入口要求 open 被拒绝；
    - return 后夹爪 open 稳定 → `pick_from_feeding` 允许；
    - 夹爪 open 稳定 → `feed_to_mouth` 因入口要求 closed 被拒绝；
    - 默认 entry 策略包含三个入口状态；
    - 默认 forbidden 策略为空。
  - `py_compile`：通过。
  - `ruff check`：本次新增代码无报错；仍只有夹爪门控 WIP 的 `SIM105`。
  - **未验证**：真实机械臂上的入口状态与策略起始姿态是否完全匹配。

- **遗留问题**：
  - 入口检查在没有新鲜 qpos 时会跳过；如果现场长期没有 qpos，仍可能进入不匹配阶段。
  - 超时目前只提示，不会自动逃生。
  - `return_*` 后夹爪闭合时无法直接进入 `pick_from_feeding`，需要先张开或调整入口策略。
  - 合法转移图只实现了默认的一条禁止规则；后续可能需要按完整任务流程扩展。

- **下一步计划**：
  1. 在目标 GPU/真机环境验证 `pick_from_home` 闭合后按 `2` 会被“非法转移”拒绝。
  2. 验证 `return_*` 后夹爪张开时能正常进入 `pick_from_feeding`；确认“return 后闭合继续喂”是否需要额外的张开步骤。
  3. 视需要扩展 `--forbid_transitions` 或实现完整合法转移表与超时自动逃生。

- **相关 Git 状态**：分支 `develop`；`meal_gate.py`、`lerobot_act_server_switch.py`、`README.md`、`tests/test_gripper_gate.py`、`TODO.md`、`DEVELOPMENT_LOG.md` 有未提交修改。
