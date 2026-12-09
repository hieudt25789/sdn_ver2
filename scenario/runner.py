import argparse
import csv
import os
import signal
import subprocess
import time
import yaml

from pathlib import Path
from datetime import datetime, timezone


BASE_DIR = Path(__file__).resolve().parents[1]

TIMELINE_FILE = BASE_DIR / "scenario" / "timeline.yaml"
DEFAULT_EVENTS_FILE = BASE_DIR / "results" / "events.csv"
CONFIG_FILE = BASE_DIR / "config" / "config.yaml"

VALID_EVENTS = {
    "start_load",
    "stop_load",
    "flood_start",
    "flood_stop",
    "server_stop",
    "server_start"
}

EVENT_FIELDS = [
    "timestamp",
    "planned_time_s",
    "actual_time_s",
    "event_type",
    "target",
    "details",
    "status"
]

# ---- Cau hinh thuc thi (co the ghi de trong config.yaml muc scenario_exec) ----
# target "h3"/"h4" -> IP backend; dung cho flood.
DEFAULT_HOST_IP = {
    "h3": "10.0.0.3",
    "h4": "10.0.0.4",
    "h5": "10.0.0.5"
}

# Host chay load generator (client) va host phat flood (attacker).
DEFAULT_LOAD_HOST = "h1"
DEFAULT_FLOOD_HOST = "h2"
DEFAULT_FLOOD_LEVEL = "high"


def load_timeline():
    with open(TIMELINE_FILE, "r", encoding="utf-8") as file:
        data = yaml.safe_load(file)

    if not isinstance(data, dict):
        raise ValueError("Timeline must be a YAML dictionary")

    scenario = data.get("scenario")
    events = data.get("events")

    if not isinstance(scenario, dict):
        raise ValueError("Missing scenario configuration")

    if not isinstance(events, list) or not events:
        raise ValueError("Timeline has no events")

    duration = scenario.get("duration_seconds")

    if not isinstance(duration, (int, float)) or duration <= 0:
        raise ValueError("Invalid scenario duration")

    previous_time = -1

    for index, event in enumerate(events):
        if not isinstance(event, dict):
            raise ValueError("Invalid event at index {}".format(index))

        event_type = event.get("type")
        event_time = event.get("time")
        target = event.get("target")

        if event_type not in VALID_EVENTS:
            raise ValueError("Unknown event: {}".format(event_type))

        if not isinstance(event_time, (int, float)):
            raise ValueError("Invalid event time at index {}".format(index))

        if event_time < 0 or event_time > duration:
            raise ValueError("Event time outside scenario")

        if event_time < previous_time:
            raise ValueError("Events must be time ordered")

        if not target:
            raise ValueError("Missing event target at index {}".format(index))

        previous_time = event_time

    return data


def load_exec_config():
    """Doc cau hinh thuc thi tu config.yaml (neu co), neu khong dung mac dinh."""
    cfg = {
        "host_ip": dict(DEFAULT_HOST_IP),
        "load_host": DEFAULT_LOAD_HOST,
        "flood_host": DEFAULT_FLOOD_HOST,
        "flood_level": DEFAULT_FLOOD_LEVEL,
        "vip": None,
        "smtp_port": None
    }

    if not CONFIG_FILE.exists():
        return cfg

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception:
        return cfg

    network = data.get("network", {})
    cfg["vip"] = network.get("vip")
    cfg["smtp_port"] = network.get("smtp_port")

    exec_cfg = data.get("scenario_exec", {})
    if isinstance(exec_cfg, dict):
        cfg["host_ip"].update(exec_cfg.get("host_ip", {}))
        cfg["load_host"] = exec_cfg.get("load_host", cfg["load_host"])
        cfg["flood_host"] = exec_cfg.get("flood_host", cfg["flood_host"])
        cfg["flood_level"] = exec_cfg.get("flood_level", cfg["flood_level"])

    return cfg


def find_file(name):
    """Tim mot file trong du an theo ten, tra ve duong dan tuyet doi hoac None."""
    for path in BASE_DIR.rglob(name):
        return str(path)
    return None


def host_pid(host):
    """PID tien trinh bash cua host Mininet (mininet:<host>), None neu khong co."""
    result = subprocess.run(
        ["pgrep", "-f",
         "^bash --norc --noediting -is mininet:{}$".format(host)],
        capture_output=True,
        text=True,
        timeout=2.0
    )

    pids = result.stdout.strip().splitlines()
    if result.returncode != 0 or not pids:
        return None

    return pids[0].strip()


def mnexec(host, argv):
    """Bao lenh argv de chay trong namespace cua host Mininet. None neu khong tim thay host."""
    pid = host_pid(host)
    if pid is None:
        return None

    return ["mnexec", "-a", pid] + argv


def write_event(writer, event, actual_time, status):
    writer.writerow({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "planned_time_s": event["time"],
        "actual_time_s": round(actual_time, 3),
        "event_type": event["type"],
        "target": event["target"],
        "details": event.get("details", ""),
        "status": status
    })


class LiveExecutor:
    """
    Thuc thi that cac su kien timeline.

    background procs (load generator, flood) duoc Popen va luu lai theo key,
    su kien dung tuong ung se ket thuc chung. server_stop/server_start chay
    dong bo qua manage.sh.
    """

    def __init__(self, cfg, scenario_name, action_builder=None):
        self.cfg = cfg
        self.scenario_name = scenario_name
        self.procs = {}
        # Cho phep test tiem action_builder gia.
        self._build = action_builder or self.build_action

        self.flood_py = find_file("flood.py")
        self.manage_sh = find_file("manage.sh")
        self.mail_generator = find_file("mail_generator.py")

        self.scenario_duration = None

    # ---- Dung lenh that cho tung loai su kien ----
    def build_action(self, event):
        etype = event["type"]
        target = event["target"]
        cfg = self.cfg

        if etype == "start_load":
            if self.mail_generator is None:
                return {"error": "khong tim thay mail_generator.py"}
            argv = ["python3", self.mail_generator, "--send",
                    "--scenario", self.scenario_name]
            return {
                "argv": mnexec(cfg["load_host"], argv),
                "background": True,
                "key": ("load", target),
                "host": cfg["load_host"]
            }

        if etype == "stop_load":
            return {"stop_key": ("load", target)}

        if etype == "flood_start":
            if self.flood_py is None:
                return {"error": "khong tim thay flood.py"}
            ip = cfg["host_ip"].get(target, target)
            duration = str(int(self.scenario_duration or 120))
            argv = ["python3", self.flood_py, ip, cfg["flood_level"], duration]
            return {
                "argv": mnexec(cfg["flood_host"], argv),
                "background": True,
                "key": ("flood", target),
                "host": cfg["flood_host"]
            }

        if etype == "flood_stop":
            return {"stop_key": ("flood", target)}

        if etype in ("server_stop", "server_start"):
            if self.manage_sh is None:
                return {"error": "khong tim thay manage.sh"}
            action = "stop" if etype == "server_stop" else "start"
            # manage.sh <action> <host> : dung/khoi dong rieng mot backend.
            # Scenario live da chay bang root nen khong can 'sudo'.
            return {
                "argv": ["bash", self.manage_sh, action, target],
                "background": False
            }

        return {"error": "loai su kien khong ho tro: {}".format(etype)}

    def _start_background(self, action):
        argv = action.get("argv")
        if argv is None:
            return "FAILED: host Mininet {} khong ton tai".format(
                action.get("host", "?"))

        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True        # nhom tien trinh rieng de kill ca cay
            )
        except Exception as exc:
            return "FAILED: {}".format(exc)

        self.procs[action["key"]] = proc
        return "EXECUTED"

    def _stop_background(self, key):
        proc = self.procs.pop(key, None)
        if proc is None:
            return "NO_PROC"

        return self._terminate(proc)

    def _terminate(self, proc):
        if proc.poll() is not None:
            return "ALREADY_EXITED"

        try:
            # Kill ca nhom tien trinh (vd python -> hping3).
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            proc.terminate()

        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                proc.kill()
            proc.wait()

        return "EXECUTED"

    def _run_sync(self, argv):
        try:
            result = subprocess.run(
                argv,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30
            )
        except Exception as exc:
            return "FAILED: {}".format(exc)

        if result.returncode == 0:
            return "EXECUTED"

        return "FAILED: rc={}".format(result.returncode)

    def execute(self, event):
        action = self._build(event)

        if "error" in action:
            return "FAILED: {}".format(action["error"])

        if "stop_key" in action:
            return self._stop_background(action["stop_key"])

        if action.get("background"):
            return self._start_background(action)

        return self._run_sync(action["argv"])

    def cleanup(self):
        """Ket thuc moi background proc con sot (neu thieu su kien dung)."""
        for key, proc in list(self.procs.items()):
            self._terminate(proc)
            self.procs.pop(key, None)


def run_scenario(dry_run=True, events_file=DEFAULT_EVENTS_FILE,
                 executor=None):
    data = load_timeline()

    scenario = data["scenario"]
    events = data["events"]
    duration = scenario["duration_seconds"]

    if not dry_run and executor is not None:
        executor.scenario_duration = duration

    events_file = Path(events_file).expanduser().resolve()
    events_file.parent.mkdir(parents=True, exist_ok=True)

    mode = "DRY-RUN" if dry_run else "LIVE"

    with open(events_file, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=EVENT_FIELDS)
        writer.writeheader()
        file.flush()

        start_time = time.monotonic()

        print("Scenario:", scenario.get("name", "unnamed"))
        print("Duration:", duration)
        print("Mode:", mode)
        print("Events file:", events_file)

        try:
            for event in events:
                wait_time = start_time + event["time"] - time.monotonic()
                if wait_time > 0:
                    time.sleep(wait_time)

                actual_time = time.monotonic() - start_time

                if dry_run:
                    status = "SIMULATED"
                else:
                    status = executor.execute(event)

                write_event(writer, event, actual_time, status)
                file.flush()

                deviation = actual_time - event["time"]

                print(
                    "[{}] planned={}s actual={:.3f}s deviation={:+.3f}s "
                    "| {} | {} | {}".format(
                        status.split(":")[0],
                        event["time"],
                        actual_time,
                        deviation,
                        event["type"],
                        event["target"],
                        status
                    )
                )
        finally:
            if not dry_run and executor is not None:
                executor.cleanup()

    print("Scenario completed.")
    print("Events saved to:", events_file)


def main():
    parser = argparse.ArgumentParser(
        description="PACT-LB scenario runner"
    )

    group = parser.add_mutually_exclusive_group(required=True)

    group.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate timeline without network actions"
    )

    group.add_argument(
        "--live",
        action="store_true",
        help="Execute real network actions (flood, server stop/start, load)"
    )

    parser.add_argument(
        "--events-output",
        default=str(DEFAULT_EVENTS_FILE),
        help="Path to the events CSV output"
    )

    args = parser.parse_args()

    if args.dry_run:
        run_scenario(dry_run=True, events_file=args.events_output)
    else:
        cfg = load_exec_config()
        data = load_timeline()
        scenario_name = data["scenario"].get("name", "scenario")

        executor = LiveExecutor(cfg, scenario_name)

        run_scenario(
            dry_run=False,
            events_file=args.events_output,
            executor=executor
        )


if __name__ == "__main__":
    main()
