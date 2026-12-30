import subprocess, time, psutil

LIMIT_MB = 200


def start():
    proc = subprocess.Popen(["python3", "app.py"])
    return proc, psutil.Process(proc.pid)


proc, stats = start()
busy = 0
while True:
    time.sleep(1)
    reason = None
    if proc.poll() is not None:
        reason = f"exited with code {proc.returncode}"
    else:
        busy = busy + 1 if stats.cpu_percent() > 80 else 0
        if stats.memory_info().rss > LIMIT_MB * 1024 * 1024:
            reason = "memory limit"
        elif busy >= 5:
            reason = "high CPU for 5 checks"
    if reason:
        print("Restarting:", reason, flush=True)
        proc.kill()
        proc.wait()
        time.sleep(2)
        proc, stats = start()
        busy = 0
