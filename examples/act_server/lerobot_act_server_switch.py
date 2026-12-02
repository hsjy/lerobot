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

"""Keyboard-switchable ACT inference server.

This is the same socket protocol as ``lerobot_act_server.py`` (8-byte
big-endian length + pickle), so the existing ROS2 ACT client keeps working.
The difference is the model layer: several checkpoints are registered at
startup and the active one is selected from the server terminal with a single
key press. The active checkpoint is server-side state, so the ``stage`` field
in ``request_chunk`` is ignored: whichever checkpoint the operator selected is
the one that answers every request.

By default it discovers ``<ckpt_root>/*/checkpoints/last/pretrained_model``
(the "last" symlink of every task directory) and binds them to ``1``, ``2``,
... in alphabetical task order. Use ``--bindings`` to override the mapping.

Usage (inside the GPU container):

    python examples/act_server/lerobot_act_server_switch.py \
        --ckpt_root outputs/20261129/part \
        --device cuda --host 0.0.0.0 --port 5555

Keyboard (server terminal, no Enter needed):

    1-6   switch to the corresponding checkpoint
    ?     print the binding menu
    l     print the active checkpoint and the resident cache
    q     shut the server down
"""

import argparse
import contextlib
import gc
import os
import select
import signal
import socket
import sys
import threading
import time
import traceback
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - Windows is not a target for this example
    termios = None
    tty = None

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lerobot_act_server import ACTEngine, recv_msg, send_msg  # noqa: E402
from meal_gate import DEFAULT_POLICY, DEFAULT_URL, MealGate, describe  # noqa: E402

DEFAULT_CKPT_ROOT = SCRIPT_DIR.parents[1] / "outputs" / "20261129" / "part"
KEY_ALPHABET = "123456789abcdefghijklmnopqrstuvwxyz"
RESERVED_KEYS = {"?", "l", "q"}


# ────────────────────────── checkpoint discovery ──────────────────────────


@dataclass(frozen=True)
class Binding:
    """One keyboard key mapped to one ``pretrained_model`` directory."""

    key: str
    label: str
    ckpt: Path
    step: str


def _label_for(ckpt: Path) -> str:
    # .../<task>/checkpoints/<step>/pretrained_model
    parents = ckpt.parents
    if len(parents) > 2 and parents[1].name == "checkpoints":
        return parents[2].name
    return ckpt.parent.name


def _step_for(ckpt: Path) -> str:
    return ckpt.parent.name


def discover_bindings(root: Path) -> list[Binding]:
    """Map one key per ``<root>/<task>/checkpoints/last`` checkpoint."""
    if not root.is_dir():
        raise FileNotFoundError(f"checkpoint root not found: {root}")

    found: list[tuple[str, Path]] = []
    for task_dir in sorted(path for path in root.iterdir() if path.is_dir()):
        ckpt = task_dir / "checkpoints" / "last" / "pretrained_model"
        if not (ckpt / "config.json").is_file():
            print(f"[binding] skipping {task_dir.name}: no {ckpt}", flush=True)
            continue
        found.append((task_dir.name, ckpt.resolve()))

    if not found:
        raise FileNotFoundError(f"no <task>/checkpoints/last/pretrained_model under {root}")
    if len(found) > len(KEY_ALPHABET):
        raise ValueError(f"{len(found)} checkpoints exceed the {len(KEY_ALPHABET)} available keys")

    return [
        Binding(
            key=KEY_ALPHABET[index],
            label=label,
            ckpt=ckpt,
            step=_step_for(ckpt),
        )
        for index, (label, ckpt) in enumerate(found)
    ]


def _resolve_binding_path(value: str, root: Path) -> Path:
    raw = Path(value).expanduser()
    candidates = (
        [raw] if raw.is_absolute() else [root / raw, root / raw / "checkpoints" / "last" / "pretrained_model"]
    )
    for candidate in candidates:
        if (candidate / "config.json").is_file():
            return candidate.resolve()
    raise FileNotFoundError(f"binding {value!r} is neither a task directory nor a pretrained_model directory")


def find_binding_by_label(bindings: list[Binding], label: str) -> Binding | None:
    for binding in bindings:
        if binding.label == label:
            return binding
    return None


def first_return_binding(bindings: list[Binding]) -> Binding | None:
    for binding in bindings:
        if binding.label.startswith("return_"):
            return binding
    return None


def parse_bindings(spec: str, root: Path) -> list[Binding]:
    """Parse ``key=task_or_path[,key=...]`` into an explicit binding list."""
    bindings: list[Binding] = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"binding entry must be key=value, got {item!r}")
        key, value = item.split("=", 1)
        key = key.strip().lower()
        if len(key) != 1:
            raise ValueError(f"binding key must be a single character, got {key!r}")
        if key in RESERVED_KEYS:
            raise ValueError(f"binding key {key!r} is reserved for the keyboard controls")
        ckpt = _resolve_binding_path(value.strip(), root)
        bindings.append(Binding(key=key, label=_label_for(ckpt), ckpt=ckpt, step=_step_for(ckpt)))
    if not bindings:
        raise ValueError("--bindings is empty")
    keys = [binding.key for binding in bindings]
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate binding keys: {keys}")
    return bindings


# ────────────────────────── switchable model pool ──────────────────────────


class SwitchableEnginePool:
    """Lazily loaded ACT engines with a small LRU cache and atomic switching."""

    def __init__(
        self,
        bindings: list[Binding],
        *,
        device: str | None,
        camera_names: list[str] | None,
        swap_rb: bool,
        cache_size: int,
        default_key: str,
    ):
        self.binding_order = bindings
        self.bindings = {binding.key: binding for binding in bindings}
        if default_key not in self.bindings:
            raise KeyError(f"default key {default_key!r} is not in {list(self.bindings)}")

        self.device = device
        self.requested_cameras = list(camera_names) if camera_names else None
        self.swap_rb = swap_rb
        self.cache_size = cache_size

        self._lock = threading.RLock()
        self._switch_lock = threading.Lock()
        self._engines: OrderedDict[str, ACTEngine] = OrderedDict()
        self._active_key: str | None = None
        self._contract: tuple[Any, ...] | None = None

        self.switch(default_key)

    def _make_engine(self, binding: Binding) -> ACTEngine:
        engine = ACTEngine(
            ckpt=binding.ckpt,
            camera_names=self.requested_cameras,
            device=self.device,
            stage=binding.label,
            swap_rb=self.swap_rb,
        )
        engine.load()
        return engine

    @staticmethod
    def _contract_of(engine: ACTEngine) -> tuple[Any, ...]:
        return (
            tuple(engine.camera_names),
            engine.state_dim,
            engine.action_dim,
            engine.image_h,
            engine.image_w,
            engine.chunk_size,
        )

    @staticmethod
    def _release(engines: list[ACTEngine]) -> None:
        if not engines:
            return
        engines.clear()
        gc.collect()
        with contextlib.suppress(Exception):
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    def _evict_locked(self) -> list[ACTEngine]:
        if self.cache_size <= 0:  # 0 means unlimited
            return []
        evicted: list[ACTEngine] = []
        while len(self._engines) > self.cache_size:
            oldest_key = next(iter(self._engines))
            if oldest_key == self._active_key:
                self._engines.move_to_end(oldest_key)
                continue
            evicted.append(self._engines.pop(oldest_key))
        return evicted

    def switch(self, key: str) -> None:
        binding = self.bindings.get(key)
        if binding is None:
            raise KeyError(f"unknown checkpoint key {key!r}; available: {list(self.bindings)}")

        # Serialise switches, but load outside self._lock so the old model keeps
        # serving requests while the new weights are read from disk.
        with self._switch_lock:
            with self._lock:
                if key in self._engines:
                    self._engines.move_to_end(key)
                    self._active_key = key
                    print(
                        f"[switch] active [{key}] {binding.label} step={binding.step} (cached)",
                        flush=True,
                    )
                    return

            print(
                f"[switch] loading [{key}] {binding.label} step={binding.step} from {binding.ckpt}",
                flush=True,
            )
            engine = self._make_engine(binding)
            contract = self._contract_of(engine)

            expected = self._contract
            if expected is not None and contract != expected:
                self._release([engine])
                raise ValueError(
                    f"checkpoint [{key}] {binding.label} contract {contract} differs from the "
                    f"active contract {expected}; all switchable checkpoints must share the same "
                    "camera/state/action contract"
                )

            with self._lock:
                if self._contract is None:
                    self._contract = contract
                duplicate = self._engines.get(key)
                if duplicate is None:
                    self._engines[key] = engine
                self._engines.move_to_end(key)
                self._active_key = key
                evicted = self._evict_locked()

            leftovers = evicted if duplicate is None else [*evicted, engine]
            n_evicted = len(evicted)
            engine = None
            duplicate = None
            self._release(leftovers)
            suffix = f", evicted {n_evicted}" if n_evicted else ""
            print(
                f"[switch] active [{key}] {binding.label} step={binding.step}{suffix}",
                flush=True,
            )

    def infer(self, request: dict[str, Any]) -> tuple[Any, float, str]:
        # Hold the lock for the whole inference so a switch cannot evict or
        # replace the model mid-request. Loading happens outside this lock.
        with self._lock:
            if self._active_key is None:
                raise RuntimeError("no active checkpoint")
            binding = self.bindings[self._active_key]
            engine = self._engines[self._active_key]
            actions, infer_ms = engine.infer(request)
            return actions, infer_ms, binding.label

    def close(self) -> None:
        with self._lock:
            engines = list(self._engines.values())
            self._engines.clear()
            self._active_key = None
        self._release(engines)

    @property
    def active_key(self) -> str:
        with self._lock:
            if self._active_key is None:
                raise RuntimeError("no active checkpoint")
            return self._active_key

    @property
    def active_binding(self) -> Binding:
        return self.bindings[self.active_key]

    def is_cached(self, key: str) -> bool:
        with self._lock:
            return key in self._engines

    @property
    def cached_keys(self) -> list[str]:
        with self._lock:
            return list(self._engines)

    @property
    def camera_names(self) -> list[str]:
        assert self._contract is not None
        return list(self._contract[0])

    @property
    def state_dim(self) -> int:
        assert self._contract is not None
        return int(self._contract[1])

    @property
    def action_dim(self) -> int:
        assert self._contract is not None
        return int(self._contract[2])

    @property
    def image_h(self) -> int:
        assert self._contract is not None
        return int(self._contract[3])

    @property
    def image_w(self) -> int:
        assert self._contract is not None
        return int(self._contract[4])

    @property
    def chunk_size(self) -> int:
        assert self._contract is not None
        return int(self._contract[5])

    @property
    def stages(self) -> list[str]:
        return [binding.label for binding in self.binding_order]

    @property
    def default_stage(self) -> str:
        return self.active_binding.label


# ────────────────────────── keyboard controls ──────────────────────────


def print_menu(pool: SwitchableEnginePool) -> None:
    print("\n[switch] checkpoints (press a key, no Enter):", flush=True)
    for binding in pool.binding_order:
        active = "*" if binding.key == pool.active_key else " "
        cached = "cached" if pool.is_cached(binding.key) else "      "
        print(
            f"  {active} [{binding.key}] {binding.label:<22} step={binding.step:<6} {cached} {binding.ckpt}",
            flush=True,
        )
    print("  ? menu   l status   q quit\n", flush=True)


def print_status(pool: SwitchableEnginePool) -> None:
    binding = pool.active_binding
    print(
        f"[switch] active [{binding.key}] {binding.label} step={binding.step}; cached={pool.cached_keys}",
        flush=True,
    )


class KeyboardController:
    """Reads single key presses from the server terminal and switches models."""

    def __init__(
        self,
        pool: SwitchableEnginePool,
        server: "SwitchableServer",
        gate: MealGate,
    ):
        self._pool = pool
        self._server = server
        self._gate = gate
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        print_menu(self._pool)
        if termios is None or tty is None or not sys.stdin.isatty():
            print(
                "[keyboard] stdin is not a TTY; keyboard switching is disabled. "
                "Run the server in an interactive terminal (docker run -it) to enable it.",
                flush=True,
            )
            return
        self._thread = threading.Thread(target=self._run, name="keyboard-switch", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def _run(self) -> None:
        assert termios is not None and tty is not None
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while not self._closed.is_set() and not self._server.stopped:
                try:
                    ready, _, _ = select.select([fd], [], [], 0.2)
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                try:
                    data = os.read(fd, 1)
                except OSError:
                    break
                if not data:
                    break
                key = data.decode("utf-8", "ignore")
                if key in ("\r", "\n"):
                    continue
                self._handle(key.lower())
        finally:
            with contextlib.suppress(Exception):
                termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

    def _handle(self, key: str) -> None:
        if key == "?":
            print_menu(self._pool)
            return
        if key == "l":
            print_status(self._pool)
            return
        if key == "q":
            print("[switch] quit requested from keyboard", flush=True)
            self._server.stop()
            return
        if key in self._pool.bindings:
            binding = self._pool.bindings[key]
            decision = self._gate.check(binding.label)
            if not decision.allowed:
                print(
                    f"[gate] {decision.reason}（{describe(decision.snapshot)}）",
                    flush=True,
                )
                if decision.auto_return:
                    self._switch_to_label(decision.auto_return, reason="自动回位")
                return
            if self._gate.is_gated(binding.label):
                print(
                    f"[gate] 允许切换到 {binding.label}：{decision.reason}"
                    f"（{describe(decision.snapshot)}）",
                    flush=True,
                )
            try:
                self._pool.switch(key)
            except Exception as exc:
                print(f"[switch] failed: {type(exc).__name__}: {exc}", flush=True)
            return
        print(f"[keyboard] unknown key {key!r}; press ? for the menu", flush=True)

    def _switch_to_label(self, label: str, *, reason: str) -> bool:
        """Switch to the checkpoint whose task label matches ``label``."""
        for binding in self._pool.binding_order:
            if binding.label != label:
                continue
            print(f"[gate] {reason}：切换到 [{binding.key}] {binding.label}", flush=True)
            try:
                self._pool.switch(binding.key)
                return True
            except Exception as exc:  # noqa: BLE001 - never kill the keyboard thread
                print(f"[gate] {reason}失败：{type(exc).__name__}: {exc}", flush=True)
                return False
        print(f"[gate] {reason}失败：找不到检查点 {label!r}", flush=True)
        return False


# ────────────────────────── socket server ──────────────────────────


class SwitchableServer:
    """TCP/Unix socket server that reuses the existing ACT wire protocol."""

    def __init__(self, pool: SwitchableEnginePool, args: argparse.Namespace):
        self._pool = pool
        self._args = args
        self._stop = threading.Event()
        self._sock_lock = threading.Lock()
        self._srv: socket.socket | None = None
        self._conn: socket.socket | None = None

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()
        with self._sock_lock:
            conn = self._conn
            srv = self._srv
        if conn is not None:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                conn.close()
        if srv is not None:
            with contextlib.suppress(OSError):
                srv.close()

    def serve(self) -> None:
        args = self._args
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

        with self._sock_lock:
            self._srv = srv
        srv.listen(1)
        print(f"[server] listening on {where}", flush=True)

        try:
            while not self.stopped:
                try:
                    conn, addr = srv.accept()
                except OSError:
                    break
                print(f"[server] client connected: {addr}", flush=True)
                with self._sock_lock:
                    self._conn = conn
                if not args.socket_path:
                    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                try:
                    self._serve_connection(conn)
                except (ConnectionResetError, BrokenPipeError):
                    print("[server] client disconnected", flush=True)
                except Exception:
                    if not self.stopped:
                        traceback.print_exc()
                finally:
                    with self._sock_lock:
                        self._conn = None
                    with contextlib.suppress(Exception):
                        conn.close()
                    if not self.stopped:
                        print("[server] waiting for next client...", flush=True)
        finally:
            with self._sock_lock:
                self._srv = None
            with contextlib.suppress(OSError):
                srv.close()
            if args.socket_path:
                with contextlib.suppress(OSError):
                    os.unlink(args.socket_path)
            print("[server] stopped", flush=True)

    def _serve_connection(self, conn: socket.socket) -> None:
        while not self.stopped:
            req = recv_msg(conn)
            if req is None:
                return
            req_type = req.get("type")
            if req_type == "hello":
                send_msg(
                    conn,
                    {
                        "type": "info",
                        "chunk_size": self._pool.chunk_size,
                        "state_dim": self._pool.state_dim,
                        "action_dim": self._pool.action_dim,
                        "camera_names": self._pool.camera_names,
                        "image_h": self._pool.image_h,
                        "image_w": self._pool.image_w,
                        "stages": self._pool.stages,
                        "default_stage": self._pool.default_stage,
                    },
                )
            elif req_type == "ping":
                send_msg(conn, {"type": "pong", "time": time.time()})
            elif req_type == "request_chunk":
                req_id = req.get("request_id", -1)
                try:
                    actions, infer_ms, used_stage = self._pool.infer(req)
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


# ────────────────────────── CLI ──────────────────────────


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "LeRobot ACT inference server with keyboard checkpoint switching "
            "(same wire protocol as lerobot_act_server.py)"
        )
    )
    parser.add_argument(
        "--ckpt_root",
        default=str(DEFAULT_CKPT_ROOT),
        help="root containing <task>/checkpoints/last/pretrained_model (default: %(default)s)",
    )
    parser.add_argument(
        "--bindings",
        default="",
        help="explicit key=task_or_path[,key=...] mapping; default: one key per task's 'last'",
    )
    parser.add_argument("--default_key", default="", help="checkpoint key selected at startup")
    parser.add_argument(
        "--camera_names",
        nargs="+",
        default=None,
        help="camera names to expose, e.g. front wrist (default: all visual features)",
    )
    parser.add_argument("--device", default=None, help="torch device (default: cuda if available)")
    parser.add_argument("--swap_rb", action="store_true", help="swap R/B channels of incoming images")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=5555)
    parser.add_argument("--socket_path", default="", help="use a Unix socket instead of TCP")
    parser.add_argument("--torch_threads", type=int, default=0, help="0 keeps the torch default")
    parser.add_argument(
        "--cache_size",
        type=int,
        default=3,
        help="number of checkpoints kept resident (LRU); 0 means unlimited",
    )
    parser.add_argument(
        "--list_bindings",
        action="store_true",
        help="print the resolved key-to-checkpoint mapping and exit",
    )
    gate = parser.add_argument_group(
        "meal-state gate",
        "refuse feeding-related switches when the vision service reports an empty/missing plate",
    )
    gate.add_argument(
        "--meal_gate_url",
        default=DEFAULT_URL,
        help="vision service state endpoint (default: %(default)s)",
    )
    gate.add_argument(
        "--meal_gate_policy",
        default=DEFAULT_POLICY,
        help="gated switches: label=require_food[+require_plate][+return:<label>];... "
        "(default: %(default)s)",
    )
    gate.add_argument("--meal_gate_timeout", type=float, default=0.8,
                      help="HTTP timeout for the state query in seconds")
    gate.add_argument("--meal_gate_max_age", type=float, default=3.0,
                      help="reject a state snapshot older than this many seconds (0 disables)")
    gate.add_argument("--meal_gate_min_stable", type=float, default=0.0,
                      help="require the state to be unchanged for at least this long (0 disables)")
    gate.add_argument("--meal_gate_fail_open", action="store_true",
                      help="allow the switch when the vision service is unreachable (default: refuse)")
    gate.add_argument("--no_meal_gate", action="store_true", help="disable the gate entirely")
    args = parser.parse_args(argv)
    if args.cache_size < 0:
        parser.error("--cache_size must be >= 0")
    if args.meal_gate_timeout <= 0:
        parser.error("--meal_gate_timeout must be > 0")
    if args.meal_gate_max_age < 0 or args.meal_gate_min_stable < 0:
        parser.error("--meal_gate_max_age / --meal_gate_min_stable must be >= 0")
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    root = Path(args.ckpt_root).expanduser()
    bindings = parse_bindings(args.bindings, root) if args.bindings else discover_bindings(root)

    if args.list_bindings:
        for binding in bindings:
            print(f"{binding.key}  {binding.label}  step={binding.step}  {binding.ckpt}")
        return

    default_key = (args.default_key or bindings[0].key).lower()
    if default_key not in {binding.key for binding in bindings}:
        raise SystemExit(f"--default_key {default_key!r} is not one of {[b.key for b in bindings]}")

    gate = MealGate(
        url=args.meal_gate_url,
        policy=args.meal_gate_policy,
        timeout=args.meal_gate_timeout,
        max_age_s=args.meal_gate_max_age,
        min_stable_s=args.meal_gate_min_stable,
        fail_open=args.meal_gate_fail_open,
        enabled=not args.no_meal_gate,
    )
    if gate.enabled:
        print(
            f"[gate] enabled url={args.meal_gate_url} policy={args.meal_gate_policy}",
            flush=True,
        )
        startup_binding = {binding.key: binding for binding in bindings}[default_key]
        startup_decision = gate.check(startup_binding.label)
        if not startup_decision.allowed:
            print(
                f"[gate] 启动检查：{startup_decision.reason}"
                f"（{describe(startup_decision.snapshot)}）",
                flush=True,
            )
            redirect = None
            if startup_decision.auto_return:
                redirect = find_binding_by_label(bindings, startup_decision.auto_return)
            if redirect is None:
                redirect = first_return_binding(bindings)
            if redirect is not None:
                print(f"[gate] 改为加载回位检查点 [{redirect.key}] {redirect.label}", flush=True)
                default_key = redirect.key
            else:
                print(
                    "[gate] 没有可用的回位检查点；仍按请求加载，请人工确认后再切换",
                    flush=True,
                )
    else:
        print("[gate] disabled (--no_meal_gate)", flush=True)

    if args.torch_threads > 0:
        import torch

        torch.set_num_threads(args.torch_threads)

    print(
        f"[server] ckpt_root={root} checkpoints={len(bindings)} cache_size={args.cache_size}",
        flush=True,
    )
    pool = SwitchableEnginePool(
        bindings,
        device=args.device,
        camera_names=args.camera_names,
        swap_rb=args.swap_rb,
        cache_size=args.cache_size,
        default_key=default_key,
    )
    server = SwitchableServer(pool, args)

    def _handle_signal(_signum, _frame):
        print("\n[server] shutdown signal received", flush=True)
        server.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    keyboard = KeyboardController(pool, server, gate)
    keyboard.start()
    try:
        server.serve()
    finally:
        keyboard.close()
        server.stop()
        pool.close()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
