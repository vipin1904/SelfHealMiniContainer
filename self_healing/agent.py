#!/usr/bin/env python3
"""
Self-Healing Monitoring Agent
- Monitors a specific target process (NOT the whole host/system)
- Predicts next-step CPU/memory trend via linear extrapolation
- Exposes Prometheus metrics on /metrics
- Sends optional webhook events to a controller
- Restarts the managed app when APP_CMD is configured

Environment variables:
  APP_CMD         - command to start and supervise (e.g. "python3 /app/app.py")
  TARGET_PID      - existing PID to monitor if APP_CMD is not set
  MEM_LIMIT_MB    - RSS limit in MB for fraction calculation (default: 200)
  CPU_THRESHOLD   - CPU fraction threshold (default: 0.90)
  MEM_THRESHOLD   - memory fraction threshold (default: 0.90)
  SAMPLE_INTERVAL - seconds between samples (default: 2.0)
  WINDOW_SIZE     - rolling window length (default: 12)
  ACTION_COOLDOWN - seconds between corrective actions (default: 30)
  AGENT_WEBHOOK   - optional webhook URL for events
  METRICS_PORT    - Prometheus metrics HTTP port (default: 9100)
"""

import os
import shlex
import signal
import subprocess
import threading
import time

import psutil
import requests
from prometheus_client import Gauge, start_http_server

SAMPLE_INTERVAL = float(os.environ.get("SAMPLE_INTERVAL", "2.0"))
WINDOW_SIZE = int(os.environ.get("WINDOW_SIZE", "12"))
CPU_THRESHOLD = float(os.environ.get("CPU_THRESHOLD", "0.90"))
MEM_THRESHOLD = float(os.environ.get("MEM_THRESHOLD", "0.90"))
MEM_LIMIT_MB = float(os.environ.get("MEM_LIMIT_MB", "200"))
ACTION_COOLDOWN = float(os.environ.get("ACTION_COOLDOWN", "30"))
WEBHOOK = os.environ.get("AGENT_WEBHOOK", "")
APP_CMD = os.environ.get("APP_CMD", "").strip()
TARGET_PID_ENV = os.environ.get("TARGET_PID", "").strip()
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9100"))

g_cpu_current = Gauge("selfheal_cpu_frac", "Target process CPU fraction")
g_mem_current = Gauge("selfheal_mem_frac", "Target process memory fraction vs MEM_LIMIT_MB")
g_cpu_pred = Gauge("selfheal_cpu_pred_frac", "Predicted CPU fraction")
g_mem_pred = Gauge("selfheal_mem_pred_frac", "Predicted memory fraction")
g_actions_total = Gauge("selfheal_actions_total", "Number of corrective actions executed")


class RollingWindow:
    def __init__(self, size):
        self.size = size
        self.buf = []

    def add(self, value):
        self.buf.append(value)
        if len(self.buf) > self.size:
            self.buf.pop(0)

    def values(self):
        return list(self.buf)


def post_event(payload):
    if not WEBHOOK:
        return
    try:
        requests.post(WEBHOOK, json=payload, timeout=3)
    except Exception:
        pass


def linear_predict(values):
    if len(values) < 2:
        return values[-1] if values else 0.0
    n = len(values)
    x_mean = (n - 1) / 2.0
    y_mean = sum(values) / n
    num = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(values))
    den = sum((i - x_mean) ** 2 for i in range(n))
    slope = 0.0 if den == 0 else num / den
    return max(0.0, values[-1] + slope)


class TargetManager:
    """Owns the monitored process: either a supervised subprocess or an external PID."""

    def __init__(self, app_cmd="", target_pid=None):
        self.app_cmd = app_cmd
        self.external_pid = target_pid
        self.proc = None
        self.ps = None
        self.lock = threading.Lock()

        if self.app_cmd:
            self._start_locked()
        elif self.external_pid is not None:
            self.ps = psutil.Process(self.external_pid)
            self.ps.cpu_percent(interval=None)
        else:
            raise ValueError("Set APP_CMD to supervise a process, or TARGET_PID to monitor an existing PID.")

    def _start_locked(self):
        args = shlex.split(self.app_cmd)
        self.proc = subprocess.Popen(args)
        self.ps = psutil.Process(self.proc.pid)
        self.ps.cpu_percent(interval=None)
        print(f"[manager] started '{self.app_cmd}' (pid={self.proc.pid})", flush=True)

    def sample(self):
        with self.lock:
            if self.proc is not None and self.proc.poll() is not None:
                return None, f"exited with code {self.proc.returncode}"
            if self.ps is None:
                return None, "no target process"
            try:
                cpu = self.ps.cpu_percent(interval=None) / 100.0
                rss_bytes = self.ps.memory_info().rss
                mem = rss_bytes / (MEM_LIMIT_MB * 1024 * 1024)
                return {"cpu": cpu, "mem": mem, "rss_mb": rss_bytes / (1024 * 1024), "pid": self.ps.pid}, None
            except psutil.NoSuchProcess:
                return None, "process disappeared"

    def throttle_nice(self, inc=5):
        with self.lock:
            if self.ps is None:
                return False, "no target process"
            try:
                old = self.ps.nice()
                new = min(19, old + inc)
                self.ps.nice(new)
                return True, f"nice {old}->{new}"
            except Exception as exc:
                return False, str(exc)

    def restart(self, graceful_timeout=5):
        with self.lock:
            if self.ps is not None:
                try:
                    self.ps.send_signal(signal.SIGTERM)
                    _, alive = psutil.wait_procs([self.ps], timeout=graceful_timeout)
                    for proc in alive:
                        proc.kill()
                        proc.wait(timeout=3)
                except psutil.NoSuchProcess:
                    pass
                except Exception as exc:
                    return False, str(exc)

            if self.app_cmd:
                time.sleep(1)
                self._start_locked()
                return True, f"restarted (pid={self.proc.pid})"

            return False, "stopped external PID (set APP_CMD to enable automatic restart)"


class Agent:
    def __init__(self):
        target_pid = int(TARGET_PID_ENV) if TARGET_PID_ENV else None
        self.manager = TargetManager(app_cmd=APP_CMD, target_pid=target_pid)
        self.cpu_w = RollingWindow(WINDOW_SIZE)
        self.mem_w = RollingWindow(WINDOW_SIZE)
        self.last_action_ts = 0.0
        self.actions_count = 0

    def cooldown_ok(self):
        return (time.time() - self.last_action_ts) >= ACTION_COOLDOWN

    def record_action(self, name, detail=None):
        self.last_action_ts = time.time()
        self.actions_count += 1
        g_actions_total.set(self.actions_count)
        post_event({"event": "action", "action": name, "detail": detail, "ts": time.time()})

    def step(self):
        sample, err = self.manager.sample()
        if err:
            print(f"[monitor] target issue: {err}", flush=True)
            if self.manager.app_cmd:
                ok, msg = self.manager.restart()
                self.record_action("restart_on_exit", {"reason": err, "ok": ok, "msg": msg})
                self.cpu_w.buf.clear()
                self.mem_w.buf.clear()
            return

        cpu = sample["cpu"]
        mem = sample["mem"]
        self.cpu_w.add(cpu)
        self.mem_w.add(mem)
        g_cpu_current.set(cpu)
        g_mem_current.set(mem)

        cpu_pred = linear_predict(self.cpu_w.values())
        mem_pred = linear_predict(self.mem_w.values())
        g_cpu_pred.set(cpu_pred)
        g_mem_pred.set(mem_pred)

        print(
            f"[monitor] pid={sample['pid']} cpu={cpu:.2f} rss={sample['rss_mb']:.1f}MB "
            f"(cpu_pred={cpu_pred:.2f} mem_pred={mem_pred:.2f})",
            flush=True,
        )

        if not self.cooldown_ok():
            return

        if mem_pred >= MEM_THRESHOLD:
            ok, msg = self.manager.restart()
            self.record_action("restart_for_mem", {"ok": ok, "msg": msg, "mem_pred": mem_pred})
            self.cpu_w.buf.clear()
            self.mem_w.buf.clear()
            print(f"[agent] restart_for_mem: {ok} ({msg})", flush=True)
        elif cpu_pred >= CPU_THRESHOLD:
            ok, msg = self.manager.throttle_nice()
            self.record_action("throttle_nice", {"ok": ok, "msg": msg, "cpu_pred": cpu_pred})
            print(f"[agent] throttle_nice: {ok} ({msg})", flush=True)

    def run(self):
        start_http_server(METRICS_PORT)
        print(f"[agent] Prometheus metrics listening on :{METRICS_PORT}/metrics", flush=True)
        try:
            while True:
                time.sleep(SAMPLE_INTERVAL)
                self.step()
        except KeyboardInterrupt:
            print("[agent] stopping", flush=True)


if __name__ == "__main__":
    Agent().run()
