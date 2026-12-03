# 待办清单（TODO.md）

> 状态说明：`TODO` 待开始 · `IN_PROGRESS` 进行中 · `BLOCKED` 受阻 · `DONE` 已完成
> 优先级：`P0` 紧急/阻塞 · `P1` 重要 · `P2` 一般/优化
> 规则：完成任务后更新状态并同步 `DEVELOPMENT_LOG.md`；已完成的旧事项可移入文末「已完成」。

## 一、进行中 / 待决策

| ID | 优先级 | 类型 | 事项 | 状态 | 备注 |
| --- | --- | --- | --- | --- | --- |
| T-002 | P1 | test | 补齐 ACT 推理服务协议 smoke test | TODO | `examples/act_server/README.md` 引用的 `test_client_protocol.py` 不存在 |
| T-003 | P1 | chore | 评估同步 `upstream/main`（`develop` 落后 58 个提交） | TODO | 需用户确认；同步前检查工作区，避免影响未提交内容 |
| T-004 | P1 | docs | 将 `examples/act_server/` 纳入示例索引/文档 | TODO | 说明检查点来源、相机名、控制频率和 ROS2 客户端兼容性 |
| T-005 | P2 | test | 为 ACT 服务增加 CPU/GPU 双路径验证 | TODO | `--device cpu` 需覆盖 `device_processor` 覆盖逻辑 |
| T-006 | P1 | test | 在目标 GPU 环境用真实权重验证键盘切换服务 | TODO | 本机仅用假引擎验证了切换/协议逻辑，未加载真实 ACT 权重 |
| T-007 | P1 | feat | 键盘切换接入餐盘状态门控（pick_from_home / pick_from_feeding） | DONE | 见 `meal_gate.py`；单元测试 15 项 + 真实 HTTP 两态验证 |
| T-008 | P1 | test | 在目标 GPU 环境验证门控 + 键盘切换的真实权重链路 | TODO | 本机未加载 ACT 权重，键盘 TTY 也未实测 |

## 二、待开发功能

| ID | 优先级 | 功能 | 状态 | 说明 |
| --- | --- | --- | --- | --- |
| F-001 | P1 | ACT 服务多阶段（`--stage_ckpts`）回归测试 | TODO | 覆盖 `stage` 选择、默认阶段和多模型常驻 |
| F-002 | P2 | ACT 服务健康检查/指标输出 | TODO | 可复用 `ping`；评估是否需要延迟、QPS 统计 |
| F-003 | P2 | 协议版本字段 | TODO | 当前 `hello` 无版本号；变更协议时需评估 ROS2 客户端兼容性 |
| F-004 | P1 | 推理中动态门控：喂食过程中食物消失时自动切回 return 检查点 | TODO | 需在 `SwitchableEnginePool.infer` 或独立监控线程里按周期查 `/state`，避免抖动需配合 `min_stable` |
| F-005 | P2 | 门控状态在终端/协议中可视化（当前门控结果、最近一次拒绝原因） | TODO | 便于现场排查"为什么按键没反应" |

## 三、已发现的 Bug / 问题

| ID | 优先级 | 问题 | 状态 | 证据 / 影响 |
| --- | --- | --- | --- | --- |
| B-001 | P1 | ACT 服务缺少 README 中描述的 `test_client_protocol.py` | TODO | `find examples/act_server -type f` 仅发现 `README.md`、`lerobot_act_server.py`（`__pycache__` 已忽略）；smoke test 命令不可直接运行 |
| B-002 | P2 | ACT 服务无 CI 覆盖 | TODO | `examples/` 不在 pytest 分层中；协议回归只能手工执行 |
| B-003 | P2 | pickle 反序列化存在安全边界 | BLOCKED | 属协议设计限制，文档已注明仅限可信网络；改造需与 ROS2 客户端同步，暂不处理 |

## 四、工程与流程

| ID | 优先级 | 事项 | 状态 | 说明 |
| --- | --- | --- | --- | --- |
| E-001 | P1 | 每次任务前检查 `git status` / 分支 / 最近提交 | DONE | 已写入 `AGENTS.md` 第 7、8 节 |
| E-002 | P1 | 建立开发日志与待办维护机制 | DONE | 本次初始化完成 |
| E-003 | P2 | 定期检查文档与代码一致性 | TODO | 发现不一致先记录，不静默修改 |
| E-004 | P2 | 为本地增量功能建立独立分支 | TODO | 建议后续 `feat/act-server` 等分支开发 |

## 五、已完成

| ID | 完成日期 | 事项 |
| --- | --- | --- |
| D-001 | 2026-12-01 | 初始化 `AGENTS.md` 管理规范、`DEVELOPMENT_LOG.md`、`TODO.md`，并增补 `README.md` 本地开发说明 |
| D-002 | 2026-12-01 | `examples/act_server/` 已随 `4211ec151` 提交（原 T-001） |
| D-003 | 2026-12-01 | 新增 `lerobot_act_server_switch.py`：6 个 `last` 权重、数字键 1-6 切换、懒加载 LRU 缓存；切换/缓存/按键/socket 协议已用假引擎测试通过 |
| D-004 | 2026-12-02 | 键盘切换接入餐盘状态门控（`meal_gate.py`）：`pick_from_home` / `pick_from_feeding` 在空盘/无盘时拒绝，后者自动回位；15 项单测 + 真实 HTTP 两态验证通过 |
| D-005 | 2026-12-02 | 默认启动权重从 `feed_to_mouth`（key 1）改为 `pick_from_home`（key 3）；`--default_key` 支持 key 或 task label |
| D-006 | 2026-12-03 | ACT 服务请求日志改为阶段事件 + 周期 `[metrics]` 汇总 + 慢请求告警，新增 `--request_log summary/all/off`，避免 30Hz 刷屏 |
| D-007 | 2026-12-03 | 新增入口条件：`pick_from_home=closed`、`pick_from_feeding=open`、`feed_to_mouth=closed`；非法转移机制已实现但默认关闭，便于单独验证入口规则；25 项门控测试通过 |
