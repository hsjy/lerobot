# LeRobot ACT inference server

A drop-in server for the ROS2 ACT client in
`ros2_humble/act_scripts/ros2_act_client.py`. The wire protocol (8-byte
big-endian length + pickle), request/response fields, and `hello`/`info`
schema are unchanged; only the model layer is different:

* checkpoint: a LeRobot `pretrained_model/` directory (`config.json`,
  `model.safetensors`, `policy_preprocessor.*`, `policy_postprocessor.*`)
  instead of `policy_best.ckpt` + `dataset_stats.pkl`;
* normalization: the checkpoint's saved processor pipelines (VISUAL / STATE /
  ACTION stats) instead of manually loaded `dataset_stats.pkl`;
* inference: `predict_action_chunk(batch)` on a dict batch instead of
  `policy(qpos, images)`.

The existing ROS2 client therefore keeps working as-is.

## Run

Inside the GPU container, using the LeRobot environment:

```bash
/root/miniconda3/envs/lerobot/bin/python \
  /workspace/lerobot/examples/act_server/lerobot_act_server.py \
  --ckpt /workspace/lerobot/outputs/<run>/checkpoints/008000/pretrained_model \
  --camera_names front wrist \
  --device cuda \
  --host 0.0.0.0 --port 5555
```

Multi-stage mode (all checkpoints stay resident, the request's `"stage"`
selects one):

```bash
... --stage_ckpts \
      grasp=/path/to/grasp/pretrained_model,\
      feed=/path/to/feed/pretrained_model,\
      return=/path/to/return/pretrained_model \
    --default_stage grasp
```

`--camera_names` defaults to every visual feature declared by the checkpoint.
Camera names must match the `observation.images.<name>` keys exactly.

## Keyboard checkpoint switching

`lerobot_act_server_switch.py` speaks the same protocol but registers several
checkpoints and switches the active one from the server terminal. It discovers
`<ckpt_root>/*/checkpoints/last/pretrained_model` (only each task's `last`
symlink) and binds them to `1`, `2`, ... in alphabetical task order. For
`outputs/20261129/part` that is:

```text
1  feed_to_mouth        4  return_from_feeding
2  pick_from_feeding    5  return_from_pick
3  pick_from_home       6  return_from_random
```

```bash
python examples/act_server/lerobot_act_server_switch.py \
  --ckpt_root outputs/20261129/part \
  --device cuda --host 0.0.0.0 --port 5555
```

In the server terminal, no Enter is needed:

```text
1-6  switch to that checkpoint
?    print the binding menu
l    print the active checkpoint and resident cache
q    shut the server down
```

Keyboard input requires a TTY, so run the container with `-it` (or
`docker exec -it`). Useful options:

- `--bindings "1=feed_to_mouth,2=pick_from_home"` — explicit `key=task` or
  `key=/path/to/pretrained_model` mapping instead of auto-discovery.
- `--default_key pick_from_home` — checkpoint loaded at startup; accepts a key
  or a task label (default: `pick_from_home`, which is key `3`; falls back to
  the first binding if that task is absent).
- `--cache_size 3` — keep the 3 most recently used models resident (LRU);
  `0` keeps every loaded model. While a new model loads, the old one keeps
  serving, so peak usage is roughly cache size + 1.
- `--list_bindings` — print the resolved mapping and exit without loading
  weights.

The `stage` field in `request_chunk` is ignored: the keyboard-selected
checkpoint answers every request and is reported back in the response's
`stage` field. All switchable checkpoints must share the same camera, state,
action and chunk-size contract; a mismatch is rejected and the active model is
kept.

## Terminal request logging

At 30 Hz a line per `request_chunk` buries stage transitions and gate
decisions. The default (`--request_log summary`) keeps event lines visible and
prints one aggregate line every 3 seconds instead:

```text
[stage] pick_from_home -> feed_to_mouth (req=7217, infer=8.4ms)
[slow] req=7301 stage=feed_to_mouth infer=95.2ms
[metrics] stage=feed_to_mouth n=90 rate=29.9/s p50=8.1ms p95=12.0ms last=7.3ms slow=0
```

- `--request_log summary` — default; stage changes, slow requests and a
  periodic `[metrics]` line only.
- `--request_log all` — restore the old per-request `[server] req=...` line.
- `--request_log off` — no request metrics; stage changes are still printed.
- `--request_log_interval 3.0` — seconds between `[metrics]` lines.
- `--slow_request_ms 90` — latency above which a `[slow]` line is printed.

Gate, switch, load and error lines are always printed regardless of the mode.

## Meal-state gate (vision-based switch limits)

Feeding-related switches can be blocked when the plate is missing or has no
food. Before switching, the server asks the vision service for the current
stable state (`GET /state`, default `http://127.0.0.1:8010/state`):

| Task label | Rule |
| --- | --- |
| `pick_from_home` | requires food on the plate; otherwise the switch is refused |
| `pick_from_feeding` | requires food on the plate; otherwise refused **and the server switches to `return_from_feeding`** |

Example terminal output:

```text
[gate] 当前餐盘没有食物，拒绝切换到 pick_from_feeding（state=plate_empty plate=True food=False）
[gate] 自动回位：切换到 [4] return_from_feeding
```

All other checkpoints (including every `return_*`) switch as before. When the
vision service is unreachable the switch is refused (fail-closed); pass
`--meal_gate_fail_open` to allow it instead.

Useful options:

- `--meal_gate_url URL` — state endpoint (default `http://127.0.0.1:8010/state`).
- `--meal_gate_policy SPEC` — default
  `pick_from_home=require_food;pick_from_feeding=require_food+return:return_from_feeding`.
  Tokens: `require_food`, `require_plate`, `return:<task label>`. Add e.g.
  `feed_to_mouth=require_food` to gate feeding as well.
- `--meal_gate_max_age 3.0` — reject a state snapshot older than this many
  seconds (uses the server-side `served_at`, not the caller's clock); `0` disables.
- `--meal_gate_min_stable 0` — require the state to be unchanged for at least
  this long; `0` disables.
- `--meal_gate_fail_open` / `--no_meal_gate` — allow on errors / disable the gate.

If the startup checkpoint is gated and currently denied, the server loads a
return checkpoint instead (the rule's `return:` label, else the first
`return_*` binding) and prints why. The vision service must be publishing
frames: a `served_at` older than `--meal_gate_max_age` is treated as "no fresh
state" and blocks the switch.

## Gripper-stage gate (stage completion)

`meal_gate.py` also turns the incoming `request_chunk.qpos[6]` (gripper width,
metres) into a stage-completion guard. This is independent of the vision gate:

| Layer | Question | Source | Default |
| --- | --- | --- | --- |
| Task admission | may this task start? | vision `GET /state` | `pick_from_home` / `pick_from_feeding` require food |
| Stage completion | is the current stage finished? | `qpos[6]` | `pick_*` need closed; `feed_to_mouth` needs open |
| Entry precondition | is the gripper in the right state to enter? | `qpos[6]` | `pick_from_home` closed; `pick_from_feeding` open; `feed_to_mouth` closed |
| Forbidden transition | is this specific stage change legal? | stage labels | none (implemented, disabled by default) |
| Escape / reset | can the operator always retreat? | keyboard | `return_from_random` |

Entry rules encode the expected entry state for each policy:

- `pick_from_home` starts from the closed state left by a return.
- `pick_from_feeding` must start from an open gripper (normally right after
  `feed_to_mouth`, or after the operator opens it for another bite). A return
  that leaves the gripper closed will refuse `pick_from_feeding` until the
  gripper is opened; use `--gripper_entry` or an escape label if you need to
  allow that path.
- `feed_to_mouth` must start closed (holding food).

The forbidden-transition layer is implemented but **disabled by default** while
the entry rules are being validated. Enable it explicitly with
`--forbid_transitions "pick_from_home->pick_from_feeding"` when you also want a
source-level rule independent of gripper state.

Before switching to another checkpoint, the current stage must reach its
terminal gripper state; otherwise the key press is refused and the active
checkpoint is kept. `return_from_random` bypasses all gates, switches
immediately, and resets the gripper gate / stage timer (the ROS client resets
its action buffer when the reported stage changes).

Defaults (from `20261129` data: closed 0.0178–0.0223 m, open 0.0274–0.0461 m):

```text
completion: pick_from_home=closed;pick_from_feeding=closed;feed_to_mouth=open
entry:      pick_from_home=closed;pick_from_feeding=open;feed_to_mouth=closed
forbidden:  (none)
closed_max=0.024  open_min=0.0265  hold=0.15s  arm=0.05s  stale=0.5s
```

Entry checks need fresh `qpos[6]`; when no fresh sample exists (for example at
startup before the client connects), the entry check is skipped and the stage
completion gate still applies afterwards.

`feed_to_mouth` deliberately has **no** meal rule: after a successful pick the
plate may be empty while the food is already in the gripper, so re-checking
`food_remaining` there would wrongly force a return.

Useful options:

- `--gripper_completion SPEC` — `label=closed|open;...`; stages not listed
  (e.g. every `return_*`) are always considered complete.
- `--gripper_entry SPEC` — `label=open|closed;...`; required gripper state
  before entering a stage. Default:
  `pick_from_home=closed;pick_from_feeding=open;feed_to_mouth=closed`.
  Pass an empty string to disable entry checks.
- `--forbid_transitions SPEC` — comma-separated `source->target` transitions
  that are always refused. Default: none (disabled). Example:
  `pick_from_home->pick_from_feeding`.
- `--gripper_escape LABELS` — comma-separated always-allowed labels (default
  `return_from_random`).
- `--gripper_closed_max` / `--gripper_open_min` — thresholds in metres.
- `--gripper_arm_open_min` / `--gripper_arm_closed_max` — the looser widths used
  only to arm a stage (e.g. a pick episode whose gripper only reached 0.0263 m).
- `--gripper_hold_s` / `--gripper_arm_s` / `--gripper_stable_window_s` /
  `--gripper_stable_delta` / `--gripper_stale_s` — time-based debounce.
- `--gripper_stage_timeout_s` — after this long without completion the refusal
  message suggests the escape label (it does not auto-switch).
- `--no_gripper_gate` — disable only the gripper layer; meal admission stays.

### Validating entry rules alone

With the default empty `--forbid_transitions`, only the entry rules (plus stage
completion and meal admission) gate switches. Use fresh `qpos[6]` samples and
check that the refusal reason says `入口要求`:

| Current stage | Gripper at switch | Target | Expected |
| --- | --- | --- | --- |
| `pick_from_home` completed | closed stable | `pick_from_feeding` | denied: entry requires `open` |
| `return_from_feeding` | closed stable | `pick_from_feeding` | denied: entry requires `open` |
| `return_from_feeding` | open stable | `pick_from_feeding` | allowed |
| `pick_from_home` completed | closed stable | `feed_to_mouth` | allowed (entry `closed`) |
| any | open stable | `feed_to_mouth` | denied: entry requires `closed` |
| `return_*` | closed stable | `pick_from_home` | allowed (entry `closed`) |
| any | any | `return_from_random` | allowed (escape) |

`tests/test_gripper_gate.py` covers these cases, including
`test_entry_alone_blocks_pick_home_to_pick_feeding` and
`test_entry_blocks_pick_from_feeding_from_return_with_closed_gripper`.

Re-enable the source-level rule after validation:

```bash
--forbid_transitions "pick_from_home->pick_from_feeding"
```

## Protocol

```
hello           -> {"type": "info", chunk_size, state_dim, action_dim,
                    camera_names, image_h, image_w, stages, default_stage}
ping            -> {"type": "pong", time}
request_chunk   {"request_id", "qpos", "images": {name: {data, dtype, shape}},
                 "chunk_size", "stage"}
                -> {"type": "action_chunk", "request_id", "action_chunk",
                    "infer_ms", "stage", "timestamp"}
```

`action_chunk` is `chunk_size x action_dim` absolute joint targets in robot
units, already un-normalized by the checkpoint's postprocessor.

## Client-side contract

* Images: RGB `uint8`, `(H, W, 3)`; the server resizes to the checkpoint's
  resolution with `INTER_AREA`. Pass `--swap_rb` only if the training data was
  recorded BGR.
* `qpos`: `state_dim` floats ordered exactly like the training data's
  `observation.state`.
* `--control_frequency` must match the training fps (the checkpoint above was
  trained at 30 Hz).

## Notes

* `--device` also overrides the device baked into the checkpoint's
  preprocessor (`device_processor`), so `--device cpu` works on CPU-only hosts.
* Images travel over the wire as `uint8`, so predictions differ from a direct
  float-image policy call by roughly quantization noise (a few 1e-5).
* The pickle protocol is only safe on a trusted host/network. Keep the port on
  `127.0.0.1` (host networking) or an internal network.

## Smoke test

Start the server, then from the ROS2 container:

```bash
python3 test_client_protocol.py --host 127.0.0.1 --port 5555 --stages ""
```

It checks `hello`, the info schema, and that a full action chunk comes back.
