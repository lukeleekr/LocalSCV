#!/usr/bin/env python3
"""Floor probe for localscv optimization.

Measures the physical minimum latency across 4 paths:
  T_ollama_hot     — direct Ollama call, warm model
  T_ollama_cold    — same call after unload
  T_worker_hot     — local-worker.sh, warm model
  T_end_to_end_hot — (stub) full /localscv path

Outputs breakdown to session.json + console.
"""

import json
import statistics
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
SESSION_FILE = ROOT / "session.json"
WORKER_SCRIPT = ROOT / "local-worker.sh"

# Default model — matches localscv SKILL.md
MODEL = "gemma4:31b-it-q8_0"
OLLAMA_URL = "http://localhost:11434"

# Prompt buckets (tiny / normal / worst-case)
PROMPTS = {
    "tiny": "What is 2+2? Reply with just the number.",
    "normal": """Write a Python function that checks if a string is a valid email address.
Requirements:
- Must contain exactly one @
- Must have at least one character before @
- Must have a domain with at least one dot
- Return True/False

Just the function, no explanation.""",
    "worst": """Review this code for bugs and security issues:

```python
import sqlite3
import os

def get_user(user_id):
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    query = f"SELECT * FROM users WHERE id = {user_id}"
    cursor.execute(query)
    return cursor.fetchone()

def read_config(filename):
    path = os.path.join('/etc/app', filename)
    with open(path) as f:
        return f.read()

def process_input(data):
    result = eval(data['expression'])
    return result
```

List all issues with severity (P0/P1/P2) and fixes.""",
}

TRIALS = 5  # median of N


def median_of_n(func, n: int = TRIALS) -> tuple[float, list[float]]:
    """Run func n times, return (median, all_durations)."""
    durations = []
    for _ in range(n):
        t0 = time.perf_counter()
        func()
        durations.append(time.perf_counter() - t0)
    return statistics.median(durations), durations


def check_ollama() -> bool:
    """Verify Ollama is running."""
    try:
        result = subprocess.run(
            ["curl", "-sf", f"{OLLAMA_URL}/api/tags"],
            capture_output=True,
            timeout=5,
        )
        return result.returncode == 0
    except Exception:
        return False


def ollama_generate(prompt: str, model: str = MODEL) -> str:
    """Direct Ollama generate call, returns response text."""
    import urllib.request
    import json as json_mod

    body = json_mod.dumps(
        {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {"num_ctx": 8192, "num_predict": 1024},
        }
    ).encode()

    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json_mod.loads(resp.read())
        return data.get("response", "")


def ollama_unload(model: str = MODEL) -> None:
    """Unload model from memory."""
    import urllib.request
    import json as json_mod

    body = json_mod.dumps(
        {
            "model": model,
            "keep_alive": 0,
        }
    ).encode()

    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except Exception:
        pass
    # Give it a moment to actually unload
    time.sleep(2)


def ollama_warmup(model: str = MODEL) -> None:
    """Warm up model with empty prompt."""
    ollama_generate("", model)


def measure_ollama_hot(prompt: str, model: str = MODEL) -> tuple[float, list[float]]:
    """Measure direct Ollama call with warm model."""
    # Ensure warm
    ollama_warmup(model)
    return median_of_n(lambda: ollama_generate(prompt, model))


def measure_ollama_cold(prompt: str, model: str = MODEL) -> tuple[float, list[float]]:
    """Measure direct Ollama call with cold model (unload first)."""
    durations = []
    for _ in range(TRIALS):
        ollama_unload(model)
        t0 = time.perf_counter()
        ollama_generate(prompt, model)
        durations.append(time.perf_counter() - t0)
    return statistics.median(durations), durations


def measure_worker_hot(prompt: str, model: str = MODEL) -> tuple[float, list[float]]:
    """Measure local-worker.sh with warm model."""
    if not WORKER_SCRIPT.exists():
        raise FileNotFoundError(f"Worker script not found: {WORKER_SCRIPT}")

    # Ensure warm
    ollama_warmup(model)

    def run_worker():
        with tempfile.TemporaryDirectory() as tmpdir:
            task_dir = Path(tmpdir)
            model_dir = task_dir / "gemma"
            model_dir.mkdir()

            # Write prompt
            (task_dir / "prompt.md").write_text(prompt)

            # Write config
            (model_dir / "config.txt").write_text(
                f"model={model}\ntemperature=0.3\nmax_tokens=1024\nnum_ctx=8192\n"
            )

            # Run worker
            subprocess.run(
                ["bash", str(WORKER_SCRIPT), str(model_dir)],
                capture_output=True,
                text=True,
                timeout=120,
            )

            # Check success
            status_file = model_dir / "status.txt"
            if status_file.exists():
                status = status_file.read_text().strip()
                if not status.startswith("DONE"):
                    raise RuntimeError(f"Worker failed: {status}")

    return median_of_n(run_worker)


def main():
    print("=" * 60)
    print("localscv Floor Probe")
    print("=" * 60)

    # Preflight
    if not check_ollama():
        print("ERROR: Ollama not running. Start with: ollama serve")
        return 1

    print(f"Model: {MODEL}")
    print(f"Trials per measurement: {TRIALS}")
    print()

    results = {
        "model": MODEL,
        "trials": TRIALS,
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "prompts": {},
    }

    for bucket, prompt in PROMPTS.items():
        print(f"--- Bucket: {bucket} ({len(prompt)} chars) ---")
        results["prompts"][bucket] = {"prompt_chars": len(prompt)}

        # T_ollama_hot
        print(f"  T_ollama_hot...", end=" ", flush=True)
        t_hot, hot_all = measure_ollama_hot(prompt)
        print(f"{t_hot:.2f}s (all: {[f'{x:.2f}' for x in hot_all]})")
        results["prompts"][bucket]["T_ollama_hot"] = round(t_hot, 3)

        # T_ollama_cold (only for normal bucket — cold starts are slow)
        if bucket == "normal":
            print(f"  T_ollama_cold...", end=" ", flush=True)
            t_cold, cold_all = measure_ollama_cold(prompt)
            print(f"{t_cold:.2f}s (all: {[f'{x:.2f}' for x in cold_all]})")
            results["prompts"][bucket]["T_ollama_cold"] = round(t_cold, 3)
            results["T_cold_penalty"] = round(t_cold - t_hot, 3)

        # T_worker_hot
        print(f"  T_worker_hot...", end=" ", flush=True)
        try:
            t_worker, worker_all = measure_worker_hot(prompt)
            print(f"{t_worker:.2f}s (all: {[f'{x:.2f}' for x in worker_all]})")
            results["prompts"][bucket]["T_worker_hot"] = round(t_worker, 3)
            results["prompts"][bucket]["T_worker_overhead"] = round(t_worker - t_hot, 3)
        except Exception as e:
            print(f"FAILED: {e}")
            results["prompts"][bucket]["T_worker_hot"] = None

        print()

    # Summary
    normal = results["prompts"].get("normal", {})
    t_hot = normal.get("T_ollama_hot", 0)
    t_cold = normal.get("T_ollama_cold", 0)
    t_worker = normal.get("T_worker_hot", 0)

    print("=" * 60)
    print("SUMMARY (normal bucket)")
    print("=" * 60)
    print(f"  T_ollama_hot:      {t_hot:.2f}s")
    if t_cold:
        print(f"  T_ollama_cold:     {t_cold:.2f}s")
        print(f"  T_cold_penalty:    {t_cold - t_hot:.2f}s")
    if t_worker:
        print(f"  T_worker_hot:      {t_worker:.2f}s")
        print(f"  T_worker_overhead: {t_worker - t_hot:.2f}s")
    print()

    # Floor estimate (hot path)
    if t_worker:
        floor = t_worker
        print(f"Floor (hot path): {floor:.2f}s")
        results["floor_sec"] = round(floor, 3)

    # Save
    SESSION_FILE.write_text(json.dumps(results, indent=2))
    print(f"\nResults saved to: {SESSION_FILE}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
