This file provides guidance to AI agents when working with code in this repository.

> **User-facing help → [`AGENT_GUIDE.md`](./AGENT_GUIDE.md)** (SO-101 setup, recording, picking a policy, training duration, eval — with copy-pasteable commands).

## Project Overview

LeRobot is a PyTorch-based library for real-world robotics, providing datasets, pretrained policies, and tools for training, evaluation, data collection, and robot control. It integrates with Hugging Face Hub for model/dataset sharing.

## Tech Stack

Python 3.12+ · PyTorch · Hugging Face (datasets, Hub, accelerate) · draccus (config/CLI) · Gymnasium (envs) · uv (package management)

## Development Setup

```bash
uv sync --locked                            # Base dependencies
uv sync --locked --extra test --extra dev   # Test + dev tools
uv sync --locked --extra all                # Everything
git lfs install && git lfs pull             # Test artifacts
```

## Key Commands

```bash
uv run pytest tests -svv --maxfail=10                 # All tests
DEVICE=cuda make test-end-to-end                      # All E2E tests
pre-commit run --all-files                           # Lint + format (ruff, typos, bandit, etc.)
```

## Architecture (`src/lerobot/`)

- **`scripts/`** — CLI entry points (`lerobot-train`, `lerobot-eval`, `lerobot-record`, etc.), mapped in `pyproject.toml [project.scripts]`.
- **`configs/`** — Dataclass configs parsed by draccus. `train.py` has `TrainPipelineConfig` (top-level). `policies.py` has `PreTrainedConfig` base. Polymorphism via `draccus.ChoiceRegistry` with `@register_subclass("name")` decorators.
- **`policies/`** — Each policy in its own subdir. All inherit `PreTrainedPolicy` (`nn.Module` + `HubMixin`) from `pretrained.py`. Factory with lazy imports in `factory.py`.
- **`processor/`** — Data transformation pipeline. `ProcessorStep` base with registry. `DataProcessorPipeline` / `PolicyProcessorPipeline` chain steps.
- **`datasets/`** — `LeRobotDataset` (episode-aware sampling + video decoding) and `LeRobotDatasetMetadata`.
- **`envs/`** — `EnvConfig` base in `configs.py`, factory in `factory.py`. Each env subclass defines `gym_kwargs` and `create_envs()`.
- **`robots/`, `motors/`, `cameras/`, `teleoperators/`** — Hardware abstraction layers.
- **`types.py`** and **`configs/types.py`** — Core type aliases and feature type definitions.

## Repository Structure (outside `src/`)

- **`tests/`** — Pytest suite organized by module. Fixtures in `tests/fixtures/`, mocks in `tests/mocks/`. Hardware tests use skip decorators from `tests/utils.py`. E2E tests via `Makefile` write to `tests/outputs/`.
- **`.github/workflows/`** — CI: `quality.yml` (pre-commit), `fast_tests.yml` (one tier per extra, selected by pytest mark, every PR), `full_tests.yml` (all extras + E2E, GPU job runs `-m gpu`, post-approval), `latest_deps_tests.yml` (daily lockfile upgrade), `security.yml` (TruffleHog), `release.yml` (PyPI publish on tags).
- **`docs/source/`** — HF documentation (`.mdx` files). Per-policy READMEs, hardware guides, tutorials. Built separately via `docs-requirements.txt` and CI workflows.
- **`examples/`** — End-user tutorials and scripts organized by use case (dataset creation, training, hardware setup).
- **`docker/`** — Dockerfiles for user (`Dockerfile.user`) and CI (`Dockerfile.internal`).
- **`benchmarks/`** — Performance benchmarking scripts.
- **Root files**: `pyproject.toml` (single source of truth for deps, build, tool config), `Makefile` (E2E test targets), `uv.lock`, `CONTRIBUTING.md` & `README.md` (general information).

## Notes

- **Mypy**: one ruleset (`[tool.mypy]` in `pyproject.toml`) checks the paths in its `files` setting, except `lerobot.rl`, the vendored `molmoact2_hf_model` and the generated `*_pb2` modules. Run it with `pre-commit run mypy --all-files`. Add type annotations when modifying code.
- **Imports**: prefer top-level imports; relative (`from .sibling import X`) across sibling files within a module, absolute (`from lerobot.module import X`) across modules.
- **Optional dependencies**: many policies, envs, and robots are behind extras (e.g., `lerobot[aloha]`, see `pyproject.toml`). Guard optional imports with `TYPE_CHECKING or _foo_available` at module top + a `require_package(...)` check at use time. Reuse the `_foo_available` flags in `utils/import_utils.py`; don't call `is_package_available`.
- **Video decoding**: datasets can store observations as video files. `LeRobotDataset` handles frame extraction, but tests need ffmpeg installed.
- **Prioritize use of `uv run`** to execute Python commands (not raw `python` or `pip`).
- **Test marks**: Fast Tests runs one tier per extra (`-m base|dataset|hardware|viz`) and the GPU job runs `-m gpu`. A test that needs the `dataset`, `hardware` or `viz` extra must be marked (`pytestmark = pytest.mark.dataset`), otherwise it only runs in `base` and skips there. A test that uses CUDA outside `tests/policies` and without `@require_cuda` needs `@pytest.mark.gpu`. Details in CONTRIBUTING.md, "Running Tests".

---

# 本地 AI Agent 项目开发管理规范

> 本节由本地团队维护，补充上方上游通用说明。涉及本地 Git 操作、文档维护和任务流程时，以本节为准。
> 代码、注释、Commit Message 使用英文；管理文档使用中文。`CLAUDE.md` 是指向本文件的软链接，不要单独修改。

## 1. 项目简介与总体架构

- **项目**：LeRobot（`lerobot` v0.6.2），基于 PyTorch 的真实机器人学习库，提供数据集、预训练策略、训练/评测、数据采集与机器人控制，并通过 Hugging Face Hub 共享模型和数据集。
- **当前检出版本**：Hugging Face 上游 `huggingface/lerobot` 的本地开发工作区。与上游保持同源，本地增量改动必须单独记录在 `DEVELOPMENT_LOG.md`，不要混入上游同步流程。
- **本地增量（进行中）**：`examples/act_server/` 是未跟踪的本地功能，为 ROS2 ACT 客户端提供 LeRobot 检查点推理服务。详见第 4 节协议说明。
- **核心数据流**：

```text
数据集 (LeRobotDataset: Parquet + MP4/图片)
        │
        ▼
Processor 管线 (归一化 / 设备 / 图像 / 动作转换)
        │
        ▼
Policy (ACT, Diffusion, Pi0, SmolVLA, GR00T, ...)
        │  select_action / predict_action_chunk
        ▼
Rollout / Eval / 推理服务 ──► Robot / Teleoperator / Camera 硬件抽象
        │
        └──► Hugging Face Hub（模型、数据集、检查点）
```

- **分层原则**：`configs` 声明配置与注册表；`policies` 只负责模型与动作预测；`processor` 负责输入输出变换；`datasets` 负责存储与采样；`envs` 负责仿真；`robots`/`teleoperators`/`cameras`/`motors` 负责硬件；`rollout`/`inference` 负责部署编排；`scripts` 只做 CLI 装配。

## 2. 开发环境与运行方式

- **Python**：>= 3.12（CI 覆盖 3.12/3.13），包管理使用 `uv`。
- **禁止**直接使用 `python`/`pip` 执行业务命令，统一使用 `uv run ...`；仅在容器内已有固定解释器（如 ACT 服务部署）时才按文档显式调用。

```bash
# 基础环境
uv sync --locked

# 开发 / 测试环境（推荐）
uv sync --locked --extra test --extra dev

# 全量依赖
uv sync --locked --extra all

# 测试数据（部分测试需要）
git lfs install && git lfs pull
```

常用命令：

```bash
uv run pytest tests -svv --maxfail=10          # 全部测试
uv run pytest tests/xxx -svv                   # 单模块测试
uv run pytest tests -m dataset                 # 按测试分层运行
DEVICE=cuda make test-end-to-end               # 端到端测试（写入 tests/outputs/）
pre-commit run --all-files                     # ruff / mypy / typos / bandit 等
```

主要 CLI 入口（定义于 `pyproject.toml [project.scripts]`）：

| 入口 | 作用 |
| --- | --- |
| `lerobot-train` | 训练策略（`TrainPipelineConfig`） |
| `lerobot-eval` | 在 LIBERO/MetaWorld 等仿真环境评测 |
| `lerobot-record` | 遥操作采集数据集 |
| `lerobot-teleoperate` | 单独遥操作 |
| `lerobot-replay` | 回放已录制数据 |
| `lerobot-rollout` | 真实机器人策略部署 |
| `lerobot-policy-server` | 远程策略推理服务端 |
| `lerobot-edit-dataset` / `lerobot-dataset-viz` | 数据集编辑与可视化 |
| `lerobot-calibrate` / `lerobot-setup-motors` / `lerobot-find-port` | 硬件标定与配置 |
| `lerobot-info` | 打印安装与环境信息 |

## 3. 核心模块及作用（`src/lerobot/`）

| 模块 | 作用 |
| --- | --- |
| `configs/` | draccus 数据类配置。`train.py::TrainPipelineConfig` 为训练顶层配置；`policies.py::PreTrainedConfig` 为策略基类；`dataset.py`、`eval.py`、`rewards.py`、`parallelism.py`、`accelerator.py` 分别覆盖数据、评测、奖励、分布式。 |
| `policies/` | 每个策略一个子目录，统一继承 `pretrained.py::PreTrainedPolicy`（`nn.Module + HubMixin`）。`factory.py` 惰性导入并构建策略/预处理器。`processor` 与策略配套保存。 |
| `processor/` | 数据变换管线。`ProcessorStep` 为基类并注册到 registry；`pipeline.py` 中的 `DataProcessorPipeline` / `PolicyProcessorPipeline` 串联步骤；包含归一化、设备、图像增强、相对动作、delta 动作、tokenizer 等步骤。 |
| `datasets/` | `LeRobotDataset`（按 episode 采样、视频解码）与 `LeRobotDatasetMetadata`。v3 格式为 Parquet + MP4/图片。 |
| `streaming/` | 训练时低层流式读取原语（episode 缓存、parquet、mp4、sidecar、range fetch）。 |
| `envs/` | `EnvConfig` 基类（`configs.py`）与 `factory.py`；实现包括 LIBERO、MetaWorld、RoboCasa、RoboMME、RoboTwin、VLABench。 |
| `robots/` / `teleoperators/` / `cameras/` / `motors/` | 硬件抽象层，统一 `connect`、`get_observation`、`send_action`、`disconnect` 等接口；第三方硬件以 `lerobot_robot_*` / `lerobot_teleoperator_*` / `lerobot_camera_*` 插件包自动发现。 |
| `rollout/` | 真实机器人 rollout 编排：控制循环策略、上下文、状态、环形缓冲、交互模式。 |
| `inference/` | 本地策略执行契约、调度、同步/异步后端、RTC、延迟统计。 |
| `remote_inference/` | 基于 Zenoh 的远程策略服务：协议、编码、客户端、服务端、部署产物加载。 |
| `transport/` | 传输后端（Zenoh、RL gRPC），均为可选依赖。 |
| `rewards/` | 奖励模型（SARM、TOPReward、Robometer、classifier）及工厂。 |
| `rl/` | HIL-SERL 等强化学习训练/推理流程。 |
| `distributed/` | 分布式训练运行时：并行维度、Accelerator 工厂、分片检查点。 |
| `optim/` | 优化器、学习率调度、EMA、梯度缩放。 |
| `transforms/` | 图像增强变换。 |
| `model/` | 机器人运动学、重力补偿等模型工具。 |
| `scripts/` | CLI 入口，只做参数解析与组件装配，业务逻辑应下沉到对应模块。 |
| `utils/` | 无重依赖的通用工具；`import_utils.py` 提供可选依赖探测。 |
| `common/` | 跨包桥接模块（允许依赖 policies/processor/configs），不被顶层包重导出。 |

## 4. 重要接口、协议与配置文件

本项目不是 ROS 工程，没有 ROS Topic/Service；对应概念如下。

### 4.1 核心 Python 接口

- **Robot**（`robots/robot.py`）：`connect()`、`is_connected`、`get_observation() -> dict`、`send_action(dict)`、`disconnect()`；配置为 `RobotConfig`。
- **Teleoperator / Camera**：与 Robot 对称的连接、观测与动作接口；摄像头统一输出 `observation.images.<name>` 键。
- **Policy**（`policies/pretrained.py`）：`select_action(batch)`、`predict_action_chunk(batch)`、`forward(batch)`、`reset()`、`get_optim_params()`；保存/加载遵循 `pretrained_model/` 目录约定。
- **Processor**：`ProcessorStep` + `DataProcessorPipeline`；策略检查点同时保存 `policy_preprocessor.*` 与 `policy_postprocessor.*`，推理必须复用它们做归一化/反归一化。
- **Env**（`envs/configs.py`）：`EnvConfig.gym_kwargs`、`create_envs()`；评测通过 `lerobot-eval` 装配。

### 4.2 策略检查点目录约定

```text
pretrained_model/
├── config.json                 # PreTrainedConfig
├── model.safetensors           # 权重
├── policy_preprocessor.json    # 输入管线（VISUAL/STATE 统计量）
└── policy_postprocessor.json   # 输出管线（ACTION 反归一化）
```

训练输出默认位于 `outputs/<date>/<run>/checkpoints/<step>/pretrained_model/`（`outputs/` 已被 `.gitignore` 忽略，不要提交）。

### 4.3 ACT 推理服务协议（`examples/act_server/`）

- 传输：TCP，帧格式为 **8 字节大端无符号长度 + pickle 负载**。
- 请求：
  - `hello` → `{"type": "info", chunk_size, state_dim, action_dim, camera_names, image_h, image_w, stages, default_stage}`
  - `ping` → `{"type": "pong", time}`
  - `request_chunk` `{request_id, qpos, images{name:{data,dtype,shape}}, chunk_size, stage}` → `{"type": "action_chunk", request_id, action_chunk, infer_ms, stage, timestamp}`
- 语义：`action_chunk` 为 `chunk_size × action_dim` 的绝对关节目标，已完成反归一化；图像为 RGB `uint8` `(H,W,3)`；`qpos` 顺序必须与训练时 `observation.state` 完全一致。
- 兼容目标：ROS2 侧 `ros2_humble/act_scripts/ros2_act_client.py` 无需修改。
- 安全：pickle 协议仅可用于可信网络；端口仅绑定内网或 `127.0.0.1`。

### 4.4 远程推理协议

- `remote_inference/`：Zenoh 上的异步策略服务，协议版本见 `protocol.py::PROTOCOL_VERSION`；服务端入口 `lerobot-policy-server`。
- `transport/services.proto`：RL 相关 gRPC 服务定义（生成文件 `*_pb2*.py`，不要手改）。

### 4.5 关键配置文件

| 文件 | 作用 |
| --- | --- |
| `pyproject.toml` | 依赖、extras、CLI 入口、ruff/mypy/pytest/interrogate 配置的唯一来源。 |
| `uv.lock` | 锁定依赖；升级需单独提交并说明原因。 |
| `Makefile` | 端到端测试目标（ACT/Diffusion/TDMPC/SmolVLA 训练与评测）。 |
| `.pre-commit-config.yaml` | 质量门禁：ruff、mypy、typos、bandit、gitleaks、prettier 等。 |
| `tests/conftest.py` | 测试分层标记注册（`base`/`dataset`/`hardware`/`viz`/`gpu`）与 GPU 跳过逻辑。 |
| `.github/workflows/` | `quality.yml`、`fast_tests.yml`、`full_tests.yml`、`latest_deps_tests.yml`、`security.yml`、`release.yml`。 |
| `src/lerobot/configs/recipes/*.yaml` | 可直接传给 `--config_path` 的配置配方。 |

## 5. 代码修改规范

1. **最小改动**：只改与任务直接相关的文件，不顺手重构、不批量格式化无关文件、不升级无关依赖。
2. **保持分层**：`scripts/` 只做装配；业务逻辑放入对应模块；跨模块使用绝对导入（`from lerobot.x import Y`），模块内兄弟文件使用相对导入。
3. **配置优先**：新增可调参数放到 dataclass 配置中，通过 draccus 暴露 CLI；策略/环境等子类使用 `@register_subclass("name")`。
4. **可选依赖**：模块顶部使用 `TYPE_CHECKING or _foo_available` 守卫，运行时用 `require_package(...)`；复用 `utils/import_utils.py` 中的标志，不要直接调用 `is_package_available`。
5. **类型与文档**：新增/修改的公共函数补齐类型注解和 Google 风格 docstring；`mypy` 检查 `src/lerobot`、`scripts`、`utils`、`conftest.py`、`setup.py`。
6. **格式**：Python 3.12、行宽 110、`ruff format` + `ruff check`；不要手工调整格式对抗工具。
7. **兼容性**：默认不破坏现有 CLI、配置字段、检查点格式和第三方插件发现机制；确需破坏性变更时必须在 `DEVELOPMENT_LOG.md` 说明迁移方案。
8. **生成物**：不要提交 `outputs/`、`.venv/`、`__pycache__/`、`*_pb2*.py`、模型权重或大型数据文件。
9. **不修改用户未提交的内容**：发现工作区已有未提交/未跟踪文件时，先判断归属；不得覆盖、删除或擅自纳入提交。

## 6. 测试与验证要求

| 改动类型 | 最低验证要求 |
| --- | --- |
| 纯文档（`.md`） | 校对链接与命令；无需运行测试，但必须在汇报中声明“未运行代码测试”。 |
| 单模块逻辑 | 运行对应 `tests/<module>` 测试；必要时补充单元测试。 |
| 策略/Processor/数据集 | 运行对应测试 + 一次小规模训练/评测 smoke（如 `make test-act-ete-train`）。 |
| 硬件相关 | 无硬件时必须说明无法验证，并给出可复现的硬件验证步骤；不得声称通过。 |
| CLI/配置变更 | 至少运行 `--help` 与一个最小命令，确认 draccus 解析正常。 |
| 提交前 | `pre-commit run --all-files`（或至少对改动文件运行 ruff/mypy）。 |

- 测试必须带正确分层标记：需要 `dataset`/`hardware`/`viz` extra 的测试要标记，CUDA 测试按 `tests/policies` 或 `@require_cuda` 规则处理。
- **测试无法执行时必须明确说明原因**（缺少依赖、无 GPU、无硬件、网络受限等），不得把未验证代码描述为“测试通过”。

## 7. Git 版本管理规范

- **开始任务前必须**检查：`git status`、`git branch --show-current`、`git log --oneline -5`。
- 不覆盖、不丢弃用户已有的未提交修改；不执行 `git reset --hard`、`git checkout -- .`、强制推送、删除分支等破坏性操作，除非用户明确授权。
- **不自动 `git push`**。远程同步（`git pull`/`git fetch`）也需先确认不会影响本地未提交改动。
- **Commit 时机**：完成一个独立功能或 Bug 修复且通过相应测试后，可以建议一次 Commit；不要求每轮调试都提交。
- **Commit 前必须获得用户同意**；提交时只暂存本次任务相关文件，禁止 `git add -A` 把无关文件或用户未跟踪文件带入。
- 实验性功能使用独立分支（如 `feat/act-server`、`fix/xxx`），不直接在 `main` 上做破坏性试验。
- Commit Message 使用英文 Conventional Commits 风格，例如：
  - `feat: add ACT inference server for ROS2 client`
  - `fix: correct action unnormalization in ACT server`
  - `refactor: extract rollout control loop`
  - `docs: initialize agent project management docs`
- 当前仓库已初始化 Git，远程为 `https://github.com/huggingface/lerobot.git`，主分支 `main`；`examples/act_server/` 目前为**用户未跟踪文件**，在用户明确指示前不得提交或删除。

## 8. Agent 每次任务的标准工作流程

1. 读取 `AGENTS.md`（本文件）。
2. 阅读 `TODO.md` 和 `DEVELOPMENT_LOG.md` 最近记录，了解上下文与遗留问题。
3. 检查 Git 当前分支、工作区状态和未提交改动。
4. 分析相关代码及调用关系（入口 → 配置 → 模块 → 测试）。
5. 制定修改计划，列出预计修改的文件和验证方式。
6. 执行代码修改，保持最小改动。
7. 运行必要测试或验证；无法运行时记录原因。
8. 检查 `git diff`，确认没有无关修改、调试代码或生成物。
9. 更新 `DEVELOPMENT_LOG.md`：任务、文件、原因、方案、测试结果、遗留问题、下一步、Commit ID。
10. 更新 `TODO.md`：完成项、新发现项、优先级与状态。
11. 汇报修改结果、测试结果和遗留问题；明确区分“已验证”和“未验证”。
12. 对已验证通过的独立任务提出 Commit 建议，等待用户同意后再提交。

## 9. Agent 必须遵守的注意事项

- 不擅自修改业务代码来“顺手优化”；本管理规范相关任务只改文档。
- 不删除或重写上游重要文档；`README.md`、`AGENTS.md`、`CONTRIBUTING.md`、`AI_POLICY.md` 的原有内容必须保留。
- 不臆造 API、配置字段、测试结果或 Commit ID；不确定时先查代码或明确标注。
- 不把密钥、Token、数据集路径、内网地址写入文档或提交。
- 不在未确认的情况下执行会改变仓库历史、远程状态或删除数据的命令。
- 发现文档与实际代码不一致时，记录到 `TODO.md`，不要静默修改。

## 10. 管理文档维护

- `AGENTS.md`：长期规范，变更需谨慎；结构性调整要同步 `DEVELOPMENT_LOG.md`。
- `DEVELOPMENT_LOG.md`：只追加，不删除历史记录；每条记录对应一次任务或一组相关改动。
- `TODO.md`：只保留当前有效事项，完成后标记 `DONE` 或移入历史；优先级使用 `P0/P1/P2`。
- `README.md`：面向使用者的安装与运行说明；管理流程细节指向本文件，不重复粘贴。
