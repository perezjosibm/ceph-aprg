#!/usr/bin/env python3
import json
import os
import subprocess
import time
from datetime import datetime, timezone
import requests

# ==========================================
# CONFIGURATION
# ==========================================
PUSHGATEWAY_URL = "http://prometheus-pushgateway:9091"
GRAFANA_URL = "http://grafana:3000"
GRAFANA_API_TOKEN = "glsa_your_grafana_service_account_token_here"

RESULTS_BASE_DIR = "./fio_results"

# Define your FIO test parameters
TEST_NAME = "randwrite_4k_qd32"
FIO_TARGET = "/dev/rbd0"  # Or path to test file on CephFS/RBD mount
FIO_ARGS = [
    "--name=ceph_bench",
    f"--filename={FIO_TARGET}",
    "--ioengine=libaio",
    "--direct=1",
    "--rw=randwrite",
    "--bs=4k",
    "--iodepth=32",
    "--numjobs=4",
    "--runtime=60",
    "--time_based",
    "--group_reporting",
]


def capture_ceph_state(run_dir: str):
    """Dumps current Ceph config and OSD tree for reproducibility."""
    commands = {
        "ceph_config.json": ["ceph", "config", "dump", "--format", "json"],
        "ceph_osd_tree.json": ["ceph", "osd", "tree", "--format", "json"],
        "ceph_status.json": ["ceph", "status", "--format", "json"],
    }
    for filename, cmd in commands.items():
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=True)
            with open(os.path.join(run_dir, filename), "w") as f:
                f.write(res.stdout)
        except Exception as e:
            print(f"[WARN] Could not capture {filename}: {e}")


def run_fio(run_id: str, output_file: str) -> tuple[int, int]:
    """Executes FIO and returns (start_time_ms, end_time_ms)."""
    cmd = ["fio"] + FIO_ARGS + ["--output-format=json", f"--output={output_file}"]
    print(f"[INFO] Running FIO ({run_id}): {' '.join(cmd)}")

    start_ms = int(time.time() * 1000)
    subprocess.run(cmd, check=True)
    end_ms = int(time.time() * 1000)

    return start_ms, end_ms


def parse_and_push_metrics(run_id: str, json_path: str):
    """Parses FIO JSON output and pushes key metrics to Prometheus Pushgateway."""
    with open(json_path, "r") as f:
        data = json.load(f)

    # With --group_reporting, aggregated stats are in jobs[0]
    job = data["jobs"][0]
    opts = data.get("global options", {})

    rw = opts.get("rw", "unknown")
    bs = opts.get("bs", "unknown")
    iodepth = opts.get("iodepth", "unknown")

    metrics_lines = []

    for op in ["read", "write"]:
        op_data = job.get(op, {})
        iops = op_data.get("iops", 0.0)
        bw_bytes = op_data.get("bw_bytes", 0)
        # Completion latency (clat) in nanoseconds -> convert to milliseconds
        clat_ns = op_data.get("clat_ns", {})
        mean_lat_ms = clat_ns.get("mean", 0.0) / 1_000_000.0
        p99_lat_ms = clat_ns.get("percentile", {}).get("99.000000", 0.0) / 1_000_000.0

        labels = f'run_id="{run_id}",op="{op}",rw="{rw}",bs="{bs}",iodepth="{iodepth}"'
        metrics_lines.append(f"fio_iops{{{labels}}} {iops}")
        metrics_lines.append(f"fio_bandwidth_bytes{{{labels}}} {bw_bytes}")
        metrics_lines.append(f"fio_latency_mean_ms{{{labels}}} {mean_lat_ms:.4f}")
        metrics_lines.append(f"fio_latency_p99_ms{{{labels}}} {p99_lat_ms:.4f}")

    payload = "\n".join(metrics_lines) + "\n"
    push_url = f"{PUSHGATEWAY_URL}/metrics/job/fio_benchmark/run_id/{run_id}"

    resp = requests.post(push_url, data=payload, timeout=10)
    resp.raise_for_status()
    print(f"[INFO] Pushed metrics to Pushgateway: {push_url}")


def create_grafana_annotation(run_id: str, start_ms: int, end_ms: int):
    """Creates a region annotation in Grafana covering the FIO test window."""
    url = f"{GRAFANA_URL}/api/annotations"
    headers = {
        "Authorization": f"Bearer {GRAFANA_API_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "time": start_ms,
        "timeEnd": end_ms,
        "tags": ["fio", TEST_NAME, run_id],
        "text": f"FIO Run: {run_id}<br>Args: {' '.join(FIO_ARGS)}",
    }

    resp = requests.post(url, headers=headers, json=payload, timeout=10)
    resp.raise_for_status()
    print(f"[INFO] Created Grafana region annotation for {run_id}")


def main():
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_id = f"{timestamp}_{TEST_NAME}"
    run_dir = os.path.join(RESULTS_BASE_DIR, run_id)
    os.makedirs(run_dir, exist_ok=True)

    fio_json_path = os.path.join(run_dir, "fio_output.json")

    # 1. Snapshot Ceph config before test
    capture_ceph_state(run_dir)

    # 2. Run FIO benchmark
    start_ms, end_ms = run_fio(run_id, fio_json_path)

    # 3. Push FIO summary metrics to Prometheus
    try:
        parse_and_push_metrics(run_id, fio_json_path)
    except Exception as e:
        print(f"[ERROR] Failed pushing to Pushgateway: {e}")

    # 4. Mark the exact window in Grafana
    try:
        create_grafana_annotation(run_id, start_ms, end_ms)
    except Exception as e:
        print(f"[ERROR] Failed creating Grafana annotation: {e}")

    print(f"[DONE] Benchmark complete. Artifacts saved to {run_dir}")


if __name__ == "__main__":
    main()

