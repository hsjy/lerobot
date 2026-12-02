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
- `--default_key 3` — checkpoint loaded at startup (default: first binding).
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
