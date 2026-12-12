import argparse
import csv
import os
import signal
import subprocess
import sys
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


VALID_LEVELS = {"low", "medium", "high"}


def load_timeline(path=TIMELINE_FILE):
    with open(path, "r", encoding="utf-8") as file:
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

        level = event.get("level")
        if level is not None and level not in VALID_LEVELS:
            raise ValueError("Invalid flood level at index {}: {}".format(index, level))

        previous_time = event_time

    return data


def pair_events(events, start_type, stop_type):
    """
    Ghep su kien bat dau voi su kien dung tuong ung (cung target, theo thu tu).
    Tra ve dict: index su kien bat dau -> thoi diem (s) cua su kien dung.
    Thieu su kien dung -> dung o cuoi kich ban (None).
    """
    pairs = {}
    open_starts = {}
    for index, event in enumerate(events):
        key = event["target"]
        if event["type"] == start_type:
            open_starts.setdefault(key, []).append(index)
        elif event["type"] == stop_type and open_starts.get(key):
            pairs[open_starts[key].pop(0)] = event["time"]
    return pairs


def flood_windows(events, load_start):
    """Cac cua so flood tinh tu luc bat dau tai: [(start, end), ...]."""
    stops = pair_events(events, "flood_start", "flood_stop")
    windows = []
    for index, event in enumerate(events):
        if event["type"] == "flood_start":
            end = stops.get(index)
            if end is None:
                continue
            windows.append((event["time"] - load_start, end - load_start))
    return windows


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


def _reset_priority():
    """
    run_experiment.sh chay runner voi 'nice -n -10' de runner (chi ngu va bam
    gio) duoc CPU kip luc khi VM ban (flood + thu lon) -> su kien dung gio.
    Tien trinh con (load generator, flood.py, hping3) dua ve muc 0 nhu binh thuong.
    """
    try:
        current = os.nice(0)
        if current < 0:
            os.nice(-current)
    except Exception:
        pass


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

    def __init__(self, cfg, scenario_name, action_builder=None,
                 run_dir=None, run_id=None, algo="PACT", timeline=None):
        self.cfg = cfg
        self.scenario_name = scenario_name
        self.procs = {}
        self.pending = []      # flood da gui SIGTERM, cho thu don o cleanup()
        self.run_dir = Path(run_dir) if run_dir else BASE_DIR / "results"
        self.run_id = run_id
        self.algo = algo
        self.timeline = timeline or {"scenario": {}, "events": []}
        self.events = self.timeline["events"]
        self.load_stops = pair_events(self.events, "start_load", "stop_load")
        self.flood_stops = pair_events(self.events, "flood_start", "flood_stop")
        # Thoi gian cho khi dung (s). Load can cho cac phien thu lon ket thuc.
        self.stop_wait = {"load": 40, "flood": 5}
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
            index = event["_index"]
            end = self.load_stops.get(index, self.scenario_duration)
            duration = max(1.0, end - event["time"])
            load = self.timeline["scenario"].get("load", {}) or {}

            # sys.executable: cung trinh thong dich (venv) voi runner,
            # tranh loi thieu yaml khi chay bang sudo.
            argv = [sys.executable, self.mail_generator, "--send",
                    "--duration", str(duration),
                    "--scenario", self.scenario_name,
                    "--algo", self.algo,
                    "--output", str(self.run_dir / "results.csv")]
            if self.run_id:
                argv += ["--run-id", self.run_id]
            for start, stop in flood_windows(self.events, event["time"]):
                argv += ["--flood-window", str(start), str(stop)]
            if "rate" in load:
                argv += ["--rate", str(load["rate"])]
            if "rate_profile" in load:
                argv += ["--rate-profile",
                         ",".join("{}:{}".format(t, r) for t, r in load["rate_profile"])]
            if "attachment_pct" in load:
                argv += ["--attachment-pct", str(load["attachment_pct"])]
            if "seed" in load:
                argv += ["--seed", str(load["seed"])]
            if "clients" in load:
                argv += ["--clients", str(load["clients"])]

            return {
                "argv": mnexec(cfg["load_host"], argv),
                "background": True,
                "key": ("load", target),
                "host": cfg["load_host"],
                "log": self.run_dir / "loadgen.log",
            }

        if etype == "stop_load":
            return {"stop_key": ("load", target)}

        if etype == "flood_start":
            if self.flood_py is None:
                return {"error": "khong tim thay flood.py"}
            ip = cfg["host_ip"].get(target, target)
            index = event["_index"]
            end = self.flood_stops.get(index, self.scenario_duration)
            # flood.py tu dung dung luc flood_stop va tu ghi flood_end.
            duration = max(1.0, end - event["time"])
            level = event.get("level", cfg["flood_level"])
            argv = [sys.executable, self.flood_py, ip, level, "{:.3f}".format(duration)]

            # flood.py ghi 'events.csv' vao thu muc hien hanh -> dat cwd rieng
            # de khong de len events.csv cua runner.
            flood_dir = self.run_dir / "flood"
            flood_dir.mkdir(parents=True, exist_ok=True)
            return {
                "argv": mnexec(cfg["flood_host"], argv),
                "background": True,
                "key": ("flood", target),
                "host": cfg["flood_host"],
                "cwd": str(flood_dir),
                "log": flood_dir / "flood_{}.log".format(target),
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

        log_path = action.get("log")
        out = open(log_path, "a") if log_path else subprocess.DEVNULL
        try:
            proc = subprocess.Popen(
                argv,
                stdout=out,
                stderr=subprocess.STDOUT if log_path else subprocess.DEVNULL,
                cwd=action.get("cwd"),
                start_new_session=True,       # nhom tien trinh rieng de kill ca cay
                preexec_fn=_reset_priority    # tien trinh con chay o muc uu tien thuong
            )
        except Exception as exc:
            return "FAILED: {}".format(exc)
        finally:
            if log_path:
                out.close()

        self.procs[action["key"]] = proc
        return "EXECUTED"

    def _stop_background(self, key):
        proc = self.procs.pop(key, None)
        if proc is None:
            return "NO_PROC"

        kind = key[0]
        if kind == "flood":
            # flood.py tu ket thuc dung gio (va tu ghi flood_end). KHONG cho
            # dong bo o day: truoc day cho toi 5 s + kill 5 s lam tre cac su
            # kien sau (M5: lech 1-4 s). Neu con chay: gui SIGTERM roi di tiep;
            # tien trinh duoc thu don (reap) o cleanup() cuoi kich ban.
            if proc.poll() is None:
                self._signal_group(proc, signal.SIGTERM)
            self.pending.append(proc)
            return "EXECUTED"

        return self._terminate(proc, wait=self.stop_wait.get(kind, 5))

    @staticmethod
    def _signal_group(proc, sig):
        """Gui tin hieu cho CA nhom tien trinh (start_new_session -> pgid = pid),
        ke ca khi tien trinh cha da thoat ma con (hping3) van con."""
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        except Exception:
            try:
                proc.send_signal(sig)
            except Exception:
                pass

    def _terminate(self, proc, wait=5):
        # Luon gui cho ca nhom: tien trinh cha co the da thoat nhung con van chay.
        self._signal_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            pass
        self._signal_group(proc, signal.SIGKILL)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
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
        for proc in self.pending:
            self._terminate(proc)
        self.pending = []


def run_scenario(dry_run=True, events_file=DEFAULT_EVENTS_FILE,
                 executor=None, timeline_file=TIMELINE_FILE):
    data = load_timeline(timeline_file)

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
            for index, event in enumerate(events):
                event["_index"] = index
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
    parser = argparse.ArgumentParser(description="PACT-LB scenario runner")

    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true",
                       help="Simulate timeline without network actions")
    group.add_argument("--live", action="store_true",
                       help="Execute real network actions (flood, server stop/start, load)")

    parser.add_argument("--timeline", default=str(TIMELINE_FILE),
                        help="File timeline YAML (vd scenario/timelines/M4.yaml)")
    parser.add_argument("--events-output", default=None,
                        help="Duong dan events.csv (mac dinh: <run-dir>/events.csv)")
    parser.add_argument("--run-dir", default=None,
                        help="Thu muc cua lan chay (results.csv, flood/, loadgen.log)")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--algo", default="PACT")

    args = parser.parse_args()

    run_dir = Path(args.run_dir).resolve() if args.run_dir else None
    if args.events_output:
        events_file = args.events_output
    elif run_dir:
        events_file = run_dir / "events.csv"
    else:
        events_file = DEFAULT_EVENTS_FILE

    if args.dry_run:
        run_scenario(dry_run=True, events_file=events_file,
                     timeline_file=args.timeline)
        return

    data = load_timeline(args.timeline)
    scenario_name = data["scenario"].get("name", "scenario")
    if run_dir is None:
        run_dir = Path(events_file).resolve().parent
    run_dir.mkdir(parents=True, exist_ok=True)

    executor = LiveExecutor(
        load_exec_config(), scenario_name,
        run_dir=run_dir, run_id=args.run_id, algo=args.algo, timeline=data
    )

    run_scenario(dry_run=False, events_file=events_file,
                 executor=executor, timeline_file=args.timeline)


if __name__ == "__main__":
    main()
