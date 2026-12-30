# SelfHealMiniContainer

This repository contains three small, connected projects exploring how containers isolate processes and how a supervising agent can detect misbehaving apps and restart them automatically:

1. **`self_heal_demo/`** — A Docker demo comparing a normal container against a self-healing container where an agent starts, monitors, and restarts a failing Python app.
2. **`mini-container/`** — A minimal Linux container runtime written in C using namespaces (`PID`, `UTS`, `Mount`, `Network`), `chroot`, BusyBox, and cgroups v2.
3. **`self_healing/`** — A metrics-based monitoring agent (Prometheus + optional webhook events) and a small Flask webhook controller, with Docker Compose and Kubernetes examples.

## Folder Structure

```text
SelfHealMiniContainer/
├── self_heal_demo/
│   ├── app.py                  # Demo app with MEM, CPU, and HANG modes
│   ├── agent.py                # Starts app.py and restarts it on crash, high RSS, or sustained CPU
│   ├── entrypoint.sh           # Launches agent.py via exec
│   ├── Dockerfile.normal       # Runs app.py directly
│   └── Dockerfile.selfheal     # Runs app.py under agent.py
├── mini-container/
│   ├── main.c                  # Minimal container runtime (namespaces + single cgroup v2 group)
│   ├── setup_rootfs.sh         # Builds a local BusyBox rootfs (not committed to git)
│   └── limit_resources.sh      # Helper script to apply CPU and memory limits to a PID
├── self_healing/
│   ├── agent.py                # Target-process monitor with Prometheus metrics and restart support
│   ├── webhook_controller.py   # Simple Flask endpoint receiving agent events
│   ├── entrypoint.sh           # Runs agent.py
│   ├── Dockerfile.agent
│   └── Dockerfile.controller
├── k8s/
│   ├── self-heal-controller.yaml
│   └── self-heal-pod.yaml
├── docker-compose.selfheal.yml
└── README.md
```

---

## 1. Self-Healing Docker Demo (`self_heal_demo/`)

A normal container just runs `app.py`. The self-healing container runs `agent.py`, which launches `app.py` itself, checks it every second, and restarts it if:

- The process exits on its own.
- Its RSS memory goes over `200 MB`.
- Its CPU stays above `80%` for 5 consecutive checks.

> **Note:** In `app.py`, `MODE=HANG` is a busy loop (`while True: pass`), so it triggers the high-CPU restart rule. Detecting a truly frozen app that uses 0% CPU would require a heartbeat check from the app, which this simple demo agent does not implement.

### Requirements
- Docker

### Build

```bash
cd self_heal_demo
docker build -t normal-demo -f Dockerfile.normal .
docker build -t selfheal-demo -f Dockerfile.selfheal .
```

### Run

Memory leak mode (allocates +10 MB per second):
```bash
docker run -it --rm -e MODE=MEM normal-demo
docker run -it --rm -e MODE=MEM selfheal-demo
```

High CPU mode:
```bash
docker run -it --rm -e MODE=CPU normal-demo
docker run -it --rm -e MODE=CPU selfheal-demo
```

Busy-loop hang mode:
```bash
docker run -it --rm -e MODE=HANG normal-demo
docker run -it --rm -e MODE=HANG selfheal-demo
```

---

## 2. Mini Container Runtime in C (`mini-container/`)

`main.c` creates isolated PID, UTS, Mount, and Network namespaces, switches into a local BusyBox root filesystem with `chroot`, and applies cgroup v2 limits (50% CPU and 100 MB memory) inside a single cgroup directory (`/sys/fs/cgroup/mycontainer`). Because cgroup v2 only lets a process belong to one group, putting both limits in the same group ensures neither limit is lost.

### Requirements
- Linux (or WSL2 with cgroup v2)
- `gcc`
- `busybox-static` (recommended so BusyBox has no missing shared libraries inside `chroot`)

```bash
sudo apt update
sudo apt install -y gcc busybox-static
```

### Setup and Run

```bash
cd mini-container
./setup_rootfs.sh
gcc -O2 -Wall -o container.out main.c
sudo ./container.out
```

You can also pass a custom rootfs or command:

```bash
sudo ./container.out --rootfs ./rootfs --cmd "ls -la /bin"
```

Exit the container shell with `exit`. The parent process waits for it to finish and removes `/sys/fs/cgroup/mycontainer`.

If you want to apply the same limits to an existing PID manually:

```bash
./limit_resources.sh <pid>
```

---

## 3. Monitoring Agent & Controller (`self_healing/`)

`self_healing/agent.py` tracks a specific target process (either launched via `APP_CMD` or attached via `TARGET_PID`), exposes Prometheus metrics on `:9100/metrics`, predicts short-term CPU/memory trend, and optionally sends events to `webhook_controller.py`.

Key environment variables:
- `APP_CMD` — Command to launch, monitor, and restart (e.g. `python3 /app/app.py`).
- `TARGET_PID` — Existing PID to monitor when `APP_CMD` is not set.
- `MEM_LIMIT_MB` — Memory limit used to calculate the memory fraction (default: `200`).
- `CPU_THRESHOLD` / `MEM_THRESHOLD` — Action thresholds (default: `0.90`).
- `AGENT_WEBHOOK` — Optional webhook URL (e.g. `http://controller:5000/event`).
- `METRICS_PORT` — Prometheus HTTP port (default: `9100`).

### Run with Docker Compose

From the repository root:

```bash
docker compose -f docker-compose.selfheal.yml up --build
```

- Metrics: `http://localhost:9100/metrics`
- Webhook controller: `http://localhost:5000/event`

### Kubernetes Manifests

Basic manifests for both the controller and agent are in `k8s/`:

```bash
kubectl apply -f k8s/self-heal-controller.yaml
kubectl apply -f k8s/self-heal-pod.yaml
```

Update the image names and `APP_CMD` in `k8s/self-heal-pod.yaml` to match your application before deploying to a cluster.
