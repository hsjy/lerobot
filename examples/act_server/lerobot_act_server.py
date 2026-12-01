#!/usr/bin/env python

# Copyright 2026 The HuggingFace Inc. team. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""ACT policy inference server for LeRobot checkpoints.

Drop-in replacement for the original ``act_server.py`` (act-plus-plus) used by
``ros2_humble/act_scripts``: the wire protocol and the responses are unchanged,
only the model layer is different. The matching client is
``ros2_act_client.py`` with its default request/response schema:

    frame  = 8-byte big-endian unsigned length + pickle payload
    hello  -> {'type': 'info', chunk_size, state_dim, action_dim, camera_names,
               image_h, image_w, stages, default_stage}
    ping   -> {'type': 'pong'}
    request_chunk {request_id, qpos, images{name:{data,dtype,shape}}, chunk_size, stage}
           -> {'type': 'action_chunk', request_id, action_chunk, infer_ms, stage, timestamp}

Differences from the original server, all inside the model layer:

* the checkpoint is a LeRobot ``pretrained_model`` directory (``config.json`` +
  ``model.safetensors`` + ``policy_pre/postprocessor.*``), not ``policy_best.ckpt``;
* normalization comes from the checkpoint's saved processor pipelines, not from
  ``dataset_stats.pkl``;
* the model is called as ``predict_action_chunk(batch)`` on a dict batch instead
  of ``policy(qpos, images)``.

Usage (inside the GPU container):

/root/miniconda3/envs/lerobot/bin/python \
    /workspace/lerobot/examples/act_server/lerobot_act_server.py \
    --ckpt /workspace/lerobot/outputs/20261125/single/cherry_dragon_mango/checkpoints/last/pretrained_model \
    --camera_names front wrist --device cuda \
    --host 0.0.0.0 --port 5555

Multi-stage mode (one checkpoint per stage, all kept resident):

    ... --stage_ckpts grasp=/path/grasp/pretrained_model,feed=/path/feed/pretrained_model \
        --default_stage grasp
"""

import argparse
import contextlib
import os
import pickle
import signal
import socket
import struct
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np

from lerobot.configs.policies import PreTrainedConfig
from lerobot.policies import make_pre_post_processors
from lerobot.policies.act import ACTPolicy
from lerobot.utils.constants import ACTION, OBS_STATE

MAX_MSG_BYTES = 256 * 1024 * 1024
OBS_IMAGE_PREFIX = "observation.images."


# ────────────────────────── socket framing ──────────────────────────


def recv_exact(sock: socket.socket, n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(min(65536, n - len(buf)))
        if not chunk:
            return None
        buf += chunk
    return buf


def recv_msg(sock: socket.socket) -> Any | None:
    header = recv_exact(sock, 8)
    if header is None:
        return None
    (size,) = struct.unpack(">Q", header)
    if size > MAX_MSG_BYTES:
        raise ValueError(f"message too large: {size} bytes")
    payload = recv_exact(sock, size)
    if payload is None:
        return None
    return pickle.loads(payload)


def send_msg(sock: socket.socket, obj: Any) -> None:
    payload = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    sock.sendall(struct.pack(">Q", len(payload)) + payload)


# ────────────────────────── model layer ──────────────────────────


def _feature_kind(feature) -> str:
    """Return 'VISUAL'/'STATE'/'ACTION' for PolicyFeature.type (enum or string)."""
    kind = getattr(feature, "type", feature)
    return getattr(kind, "value", kind)


def _resolve_device(requested: str | None) -> str:
    import torch

    device = requested or ("cuda" if torch.cuda.is_available() else "cpu")
    if device.startswith("cuda") and not torch.cuda.is_available():
        raise RuntimeError(f"device={device!r} requested but CUDA is not available")
    return device


class ACTEngine:
    """One LeRobot ACT checkpoint plus its pre/post processors."""

    def __init__(
        self,
        ckpt: str | Path,
        camera_names: list[str] | None,
        device: str | None,
        stage: str | None = None,
        swap_rb: bool = False,
    ):
        self.ckpt = Path(ckpt)
        self.stage = stage
        self.swap_rb = swap_rb
        self.device = _resolve_device(device)
        self.requested_cameras = list(camera_names) if camera_names else None

        self.policy = None
        self.pre = None
        self.post = None
        self.torch = None
        self.cv2 = None

    def load(self) -> None:
        import cv2
        import torch

        self.torch = torch
        self.cv2 = cv2

        if not self.ckpt.is_dir():
            raise FileNotFoundError(f"checkpoint directory not found: {self.ckpt}")
        if not (self.ckpt / "config.json").is_file():
            raise FileNotFoundError(f"missing config.json in {self.ckpt}")

        cfg = PreTrainedConfig.from_pretrained(self.ckpt)
        cfg.device = self.device

        print(
            f"[server] loading ACT checkpoint {self.ckpt} (stage={self.stage}, device={self.device})",
            flush=True,
        )
        self.policy = ACTPolicy.from_pretrained(self.ckpt, config=cfg)
        self.policy.eval()

        # Normalization statistics live in the checkpoint's processors. The saved
        # preprocessor may target another device, so pin it to the runtime device.
        self.pre, self.post = make_pre_post_processors(
            self.policy.config,
            pretrained_path=self.ckpt,
            preprocessor_overrides={"device_processor": {"device": self.device}},
        )

        self._derive_contract()
        self._warmup()

        print(
            f"[server] ready (stage={self.stage}, cameras={self.camera_names}, "
            f"image={self.image_h}x{self.image_w}, state_dim={self.state_dim}, "
            f"action_dim={self.action_dim}, chunk_size={self.chunk_size})",
            flush=True,
        )

    def _derive_contract(self) -> None:
        config = self.policy.config
        features = config.input_features or {}

        visual_keys = [key for key, feature in features.items() if _feature_kind(feature) == "VISUAL"]
        if not visual_keys:
            raise ValueError("checkpoint declares no visual features")
        self.visual_keys = visual_keys

        if self.requested_cameras:
            wanted = [f"{OBS_IMAGE_PREFIX}{name}" for name in self.requested_cameras]
            missing = [key for key in wanted if key not in features]
            if missing:
                raise ValueError(
                    f"camera_names={self.requested_cameras} do not match checkpoint features "
                    f"{visual_keys} (missing {missing})"
                )
            self.visual_keys = wanted
            self.camera_names = list(self.requested_cameras)
        else:
            self.camera_names = [key.removeprefix(OBS_IMAGE_PREFIX) for key in visual_keys]

        if OBS_STATE not in features:
            raise ValueError(f"checkpoint has no {OBS_STATE} input feature")
        self.state_dim = int(features[OBS_STATE].shape[0])

        action_feature = (config.output_features or {}).get(ACTION)
        if action_feature is None:
            raise ValueError("checkpoint has no action output feature")
        self.action_dim = int(action_feature.shape[0])

        _, self.image_h, self.image_w = (int(v) for v in features[self.visual_keys[0]].shape)
        for key in self.visual_keys:
            _, h, w = (int(v) for v in features[key].shape)
            if (h, w) != (self.image_h, self.image_w):
                raise ValueError(
                    f"all cameras must share a resolution, got {key}={(h, w)} vs "
                    f"{self.visual_keys[0]}={(self.image_h, self.image_w)}"
                )

        self.chunk_size = int(getattr(config, "chunk_size", 0) or 0)
        if self.chunk_size <= 0:
            raise ValueError("checkpoint config has no positive chunk_size")

    def _decode_image(self, item: Any, camera: str) -> np.ndarray:
        if isinstance(item, np.ndarray):
            image = item
        else:
            if not isinstance(item, dict) or "data" not in item or "shape" not in item:
                raise ValueError(f"camera {camera!r} payload must carry data/shape")
            dtype = np.dtype(item.get("dtype", "uint8"))
            image = np.frombuffer(item["data"], dtype=dtype).reshape(tuple(item["shape"]))
        if image.ndim != 3 or image.shape[2] != 3:
            raise ValueError(f"camera {camera!r} image must be (H, W, 3), got {image.shape}")

        if self.swap_rb:
            image = image[:, :, ::-1]
        if image.shape[0] != self.image_h or image.shape[1] != self.image_w:
            image = self.cv2.resize(image, (self.image_w, self.image_h), interpolation=self.cv2.INTER_AREA)
        if image.dtype != np.uint8:
            image = np.clip(image, 0, 255).astype(np.uint8)
        return np.ascontiguousarray(image)

    def _build_batch(self, qpos: Any, images: dict[str, Any]) -> dict[str, Any]:
        torch = self.torch
        qpos = np.asarray(qpos, dtype=np.float32).reshape(-1)
        if qpos.size != self.state_dim:
            raise ValueError(f"qpos must have {self.state_dim} dims, got {qpos.size}")

        batch: dict[str, Any] = {OBS_STATE: torch.from_numpy(qpos)}
        for camera in self.camera_names:
            if camera not in images:
                raise KeyError(f"request is missing camera {camera!r}; got {list(images)}")
            image = self._decode_image(images[camera], camera)
            # (H, W, 3) uint8 [0, 255] -> (3, H, W) float32 [0, 1]
            tensor = torch.from_numpy(image).float().div_(255.0).permute(2, 0, 1).contiguous()
            batch[f"{OBS_IMAGE_PREFIX}{camera}"] = tensor
        return batch

    def _warmup(self) -> None:
        torch = self.torch
        batch = {OBS_STATE: torch.zeros(self.state_dim, dtype=torch.float32)}
        for key in self.visual_keys:
            batch[key] = torch.zeros(3, self.image_h, self.image_w, dtype=torch.float32)
        started = time.time()
        with torch.inference_mode():
            prepared = self.pre(batch)
            self.policy.predict_action_chunk(prepared)
        print(f"[server] warmup done in {time.time() - started:.3f}s", flush=True)

    def infer(self, request: dict[str, Any]) -> tuple[np.ndarray, float]:
        torch = self.torch

        batch = self._build_batch(request["qpos"], request.get("images") or {})
        started = time.time()
        with torch.inference_mode():
            prepared = self.pre(batch)
            actions = self.policy.predict_action_chunk(prepared)
            actions = self.post(actions)
        infer_ms = (time.time() - started) * 1000.0

        # (1, chunk_size, action_dim) -> (chunk_size, action_dim), robot units, CPU.
        actions = actions[0].float().cpu().numpy().astype(np.float32, copy=False)

        chunk_size = int(request.get("chunk_size", self.chunk_size) or self.chunk_size)
        if chunk_size <= 0:
            chunk_size = self.chunk_size
        if len(actions) > chunk_size:
            actions = actions[:chunk_size]
        elif len(actions) < chunk_size:
            pad = np.repeat(actions[-1:], chunk_size - len(actions), axis=0)
            actions = np.concatenate([actions, pad], axis=0)
        return actions, infer_ms


class EnginePool:
    """Single-checkpoint mode or one resident checkpoint per stage."""

    def __init__(self, engines: dict[str, ACTEngine], default_stage: str):
        self.engines = engines
        self.default_stage = default_stage
        first = next(iter(engines.values()))
        self.camera_names = first.camera_names
        self.state_dim = first.state_dim
        self.action_dim = first.action_dim
        self.image_h = first.image_h
        self.image_w = first.image_w
        self.chunk_size = first.chunk_size
        for name, engine in engines.items():
            if (engine.camera_names, engine.state_dim, engine.action_dim, engine.chunk_size) != (
                self.camera_names,
                self.state_dim,
                self.action_dim,
                self.chunk_size,
            ):
                raise ValueError(f"stage {name!r} contract differs from the first stage")

    @property
    def stages(self) -> list[str]:
        return [] if list(self.engines) == [""] else list(self.engines)

    def select(self, stage: str | None) -> tuple[str, ACTEngine]:
        if list(self.engines) == [""]:
            return self.default_stage, self.engines[""]
        if stage is None or stage == "":
            stage = self.default_stage
        if stage not in self.engines:
            raise KeyError(f"unknown stage {stage!r}; available: {list(self.engines)}")
        return stage, self.engines[stage]

    def infer(self, request: dict[str, Any]) -> tuple[np.ndarray, float, str]:
        used_stage, engine = self.select(request.get("stage"))
        actions, infer_ms = engine.infer(request)
        return actions, infer_ms, used_stage


# ────────────────────────── server loop ──────────────────────────


def serve_forever(pool: EnginePool, args) -> None:
    if args.socket_path:
        if os.path.exists(args.socket_path):
            os.unlink(args.socket_path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(args.socket_path)
        where = args.socket_path
    else:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((args.host, args.port))
        where = f"{args.host}:{args.port}"

    srv.listen(1)
    print(f"[server] listening on {where}", flush=True)

    running = True

    def _stop(_sig, _frame):
        nonlocal running
        running = False
        srv.close()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    while running:
        try:
            conn, addr = srv.accept()
        except OSError:
            break
        print(f"[server] client connected: {addr}", flush=True)
        if not args.socket_path:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            while running:
                req = recv_msg(conn)
                if req is None:
                    break
                req_type = req.get("type")
                if req_type == "hello":
                    send_msg(
                        conn,
                        {
                            "type": "info",
                            "chunk_size": pool.chunk_size,
                            "state_dim": pool.state_dim,
                            "action_dim": pool.action_dim,
                            "camera_names": pool.camera_names,
                            "image_h": pool.image_h,
                            "image_w": pool.image_w,
                            "stages": pool.stages,
                            "default_stage": pool.default_stage,
                        },
                    )
                elif req_type == "ping":
                    send_msg(conn, {"type": "pong", "time": time.time()})
                elif req_type == "request_chunk":
                    req_id = req.get("request_id", -1)
                    try:
                        actions, infer_ms, used_stage = pool.infer(req)
                        send_msg(
                            conn,
                            {
                                "type": "action_chunk",
                                "request_id": req_id,
                                "action_chunk": actions.tolist(),
                                "infer_ms": infer_ms,
                                "stage": used_stage,
                                "timestamp": time.time(),
                            },
                        )
                        print(
                            f"[server] req={req_id} stage={used_stage} "
                            f"chunk={actions.shape} infer={infer_ms:.1f}ms",
                            flush=True,
                        )
                    except Exception as exc:  # return an error instead of dropping the client
                        traceback.print_exc()
                        send_msg(
                            conn,
                            {
                                "type": "error",
                                "request_id": req_id,
                                "message": f"{type(exc).__name__}: {exc}",
                            },
                        )
                else:
                    send_msg(conn, {"type": "error", "message": f"unknown type {req_type}"})
        except (ConnectionResetError, BrokenPipeError):
            print("[server] client disconnected", flush=True)
        except Exception:
            traceback.print_exc()
        finally:
            with contextlib.suppress(Exception):
                conn.close()
            print("[server] waiting for next client...", flush=True)


# ────────────────────────── CLI ──────────────────────────


def parse_stage_ckpts(spec: str) -> dict[str, str]:
    stages: dict[str, str] = {}
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"stage entry must be name=path, got {item!r}")
        name, path = item.split("=", 1)
        stages[name.strip()] = path.strip()
    if not stages:
        raise ValueError("--stage_ckpts is empty")
    return stages


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="LeRobot ACT inference server (drop-in for ros2_act_client.py)"
    )
    parser.add_argument("--ckpt", default=None, help="LeRobot pretrained_model directory")
    parser.add_argument(
        "--stage_ckpts",
        default="",
        help="name=pretrained_model_dir[,name=dir...]; one resident policy per stage",
    )
    parser.add_argument("--default_stage", default="", help="stage used when a request omits one")
    parser.add_argument(
        "--camera_names",
        nargs="+",
        default=None,
        help="camera names to expose, e.g. front wrist (default: all visual features in the ckpt)",
    )
    parser.add_argument("--device", default=None, help="torch device (default: cuda if available)")
    parser.add_argument("--swap_rb", action="store_true", help="swap R/B channels of incoming images")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=5555)
    parser.add_argument("--socket_path", default="", help="use a Unix socket instead of TCP")
    parser.add_argument("--torch_threads", type=int, default=0, help="0 keeps the torch default")
    args = parser.parse_args(argv)

    if not args.ckpt and not args.stage_ckpts:
        parser.error("one of --ckpt or --stage_ckpts is required")
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    import torch

    if args.torch_threads > 0:
        torch.set_num_threads(args.torch_threads)

    if args.stage_ckpts:
        specs = parse_stage_ckpts(args.stage_ckpts)
        default_stage = args.default_stage or next(iter(specs))
        engines = {
            name: ACTEngine(
                ckpt=path,
                camera_names=args.camera_names,
                device=args.device,
                stage=name,
                swap_rb=args.swap_rb,
            )
            for name, path in specs.items()
        }
    else:
        default_stage = args.default_stage
        engines = {
            "": ACTEngine(
                ckpt=args.ckpt,
                camera_names=args.camera_names,
                device=args.device,
                stage=None,
                swap_rb=args.swap_rb,
            )
        }

    for engine in engines.values():
        engine.load()

    pool = EnginePool(engines, default_stage)
    print(
        f"[server] stages={pool.stages or ['<single>']} default={pool.default_stage or '<none>'}",
        flush=True,
    )
    serve_forever(pool, args)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
