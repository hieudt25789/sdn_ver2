#!/usr/bin/env python3
"""
Hieu chinh muc flood (viec ngay 12/12).

Voi moi cau hinh flood: chay hping3 tu host flood (h2) toi server muc tieu,
dong thoi ping tu h1 toi server do, roi do RTT trung binh, Loss va CPU VM.
So voi luc khong flood (baseline) de biet cau hinh nao dat dieu kien M4:
  RTT tang >= 3 lan  HOAC  Loss >= 20%,  ma CPU VM van chua bao hoa.

Can: Mininet + Controller dang chay (./start.sh K2 PACT), chay bang sudo.

  sudo python3 scripts/calibrate_flood.py
  sudo python3 scripts/calibrate_flood.py --target h3 --seconds 20 \
      --configs baseline u100000:64 u20000:64 u5000:512 u1000:1000 flood:64

Cau hinh "uX:S" = hping3 -i uX (X micro-giay giua 2 goi) voi goi S byte;
"flood:S" = hping3 --flood. Ket qua ghi them vao results/calibration.csv.
Sau khi chon, sua LEVELS trong server/flood.py (low/medium/high) cho khop.
"""

import argparse
import csv
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "scenario"))
from runner import mnexec  # noqa: E402

HOST_IP = {"h3": "10.0.0.3", "h4": "10.0.0.4", "h5": "10.0.0.5"}

PING_RE = re.compile(r"(\d+) packets transmitted, (\d+) received")
RTT_RE = re.compile(r"= [\d.]+/([\d.]+)/([\d.]+)/")


FLOOD_PY = str(PROJECT_DIR / "server" / "flood.py")


def parse_config(text):
    """
    baseline | uN:S | flood:S  -> goi hping3 truc tiep
    bwN:S                      -> goi server/flood.py (dat bang thong h2 = N Mbit/s
                                  roi hping3 --flood), giong het luc chay kich ban
    """
    if text == "baseline":
        return None
    if text.startswith("bw"):
        return ["__flood_py__", text]
    mode, size = text.split(":")
    argv = ["hping3", "--icmp", "-d", size]
    if mode == "flood":
        argv.append("--flood")
    elif mode.startswith("u"):
        argv += ["-i", mode]
    else:
        raise ValueError("Cau hinh khong hop le: " + text)
    return argv


def parse_ping(out):
    sent = recv = 0
    avg = mx = None
    m = PING_RE.search(out)
    if m:
        sent, recv = int(m.group(1)), int(m.group(2))
    m = RTT_RE.search(out)
    if m:
        avg, mx = float(m.group(1)), float(m.group(2))
    loss = round((1 - recv / sent) * 100, 2) if sent else 100.0
    return avg, mx, loss


def cpu_sampler(seconds):
    return subprocess.Popen(["vmstat", "-n", "1", str(int(seconds) + 1)],
                            stdout=subprocess.PIPE, text=True)


def cpu_summary(proc):
    out, _ = proc.communicate()
    lines = [l.split() for l in out.splitlines() if l.strip()]
    hdr = next((l for l in lines if "id" in l and "us" in l), None)
    if not hdr:
        return None, None
    col = hdr.index("id")
    idle = [int(l[col]) for l in lines if l[0].isdigit()][1:]  # bo mau dau (trung binh tu luc boot)
    if not idle:
        return None, None
    return 100 - sum(idle) / len(idle), 100 - min(idle)


def run_one(cfg, target_ip, args):
    flood_argv = parse_config(cfg)
    flood = None
    env = None
    if flood_argv and flood_argv[0] == "__flood_py__":
        import os
        env = dict(os.environ, FLOOD_LEVELS="cal=" + flood_argv[1],
                   FLOOD_EVENTS_CSV="/tmp/calibrate_flood_events.csv")
        flood_argv = [sys.executable, FLOOD_PY, target_ip, "cal", str(args.seconds + 5)]
        target_arg = []
    else:
        target_arg = [target_ip]
    if flood_argv:
        cmd = mnexec(args.flood_host, flood_argv + target_arg)
        if cmd is None:
            sys.exit("Khong tim thay host Mininet {}".format(args.flood_host))
        flood = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True, env=env)
        time.sleep(2)  # cho flood on dinh

    count = int(args.seconds / 0.2)
    cpu = cpu_sampler(args.seconds)
    ping_cmd = mnexec(args.probe_host, ["ping", "-i", "0.2", "-W", "1",
                                        "-c", str(count), target_ip])
    if ping_cmd is None:
        sys.exit("Khong tim thay host Mininet {}".format(args.probe_host))
    out = subprocess.run(ping_cmd, capture_output=True, text=True).stdout

    if flood:
        flood.terminate()          # flood.py tu tra bang thong h2 ve 100 Mbit/s
        try:
            flood.wait(timeout=5)
        except subprocess.TimeoutExpired:
            flood.kill()
    cpu_avg, cpu_peak = cpu_summary(cpu)
    avg, mx, loss = parse_ping(out)
    return {"config": cfg, "rtt_avg_ms": avg, "rtt_max_ms": mx, "loss_pct": loss,
            "cpu_avg_pct": cpu_avg, "cpu_peak_pct": cpu_peak}


def main():
    p = argparse.ArgumentParser(description="Hieu chinh muc flood")
    p.add_argument("--target", default="h3")
    p.add_argument("--flood-host", default="h2")
    p.add_argument("--probe-host", default="h1")
    p.add_argument("--seconds", type=float, default=20)
    p.add_argument("--configs", nargs="+",
                   default=["baseline", "bw27:1400", "bw40:1400", "bw50:1400",
                            "bw70:1400", "bw95:1400"])
    args = p.parse_args()

    target_ip = HOST_IP.get(args.target, args.target)
    rows = []
    base = None
    print("Target {} ({}) | flood tu {} | ping tu {} | {} s moi cau hinh".format(
        args.target, target_ip, args.flood_host, args.probe_host, args.seconds))
    print("{:<12} {:>9} {:>9} {:>7} {:>8} {:>8} {:>7}  {}".format(
        "config", "rtt_avg", "rtt_max", "loss%", "x_base", "cpu_avg", "cpu_pk", "M4?"))

    for cfg in args.configs:
        r = run_one(cfg, target_ip, args)
        if cfg == "baseline":
            base = r["rtt_avg_ms"]
        ratio = (r["rtt_avg_ms"] / base) if (base and r["rtt_avg_ms"]) else None
        r["ratio_vs_base"] = ratio
        vm_ok = r["cpu_peak_pct"] is None or r["cpu_peak_pct"] < 95
        ok = cfg != "baseline" and ((ratio or 0) >= 3 or r["loss_pct"] >= 20)
        r["m4_ok"] = ok and vm_ok
        verdict = "-" if cfg == "baseline" else ("DAT" if r["m4_ok"] else
                                                  ("VM QUA TAI" if ok else "chua"))
        f = lambda v, n=1: "-" if v is None else "{:.{}f}".format(v, n)
        print("{:<12} {:>9} {:>9} {:>7} {:>8} {:>8} {:>7}  {}".format(
            cfg, f(r["rtt_avg_ms"], 2), f(r["rtt_max_ms"], 2), f(r["loss_pct"]),
            f(ratio, 2), f(r["cpu_avg_pct"]), f(r["cpu_peak_pct"]), verdict))
        r["target"] = args.target
        r["time"] = datetime.now().isoformat(timespec="seconds")
        rows.append(r)
        time.sleep(3)  # de hang doi xa het giua 2 cau hinh

    out = PROJECT_DIR / "results" / "calibration.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    with open(out, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["time", "target", "config", "rtt_avg_ms",
                                           "rtt_max_ms", "loss_pct", "ratio_vs_base",
                                           "cpu_avg_pct", "cpu_peak_pct", "m4_ok"])
        if new:
            w.writeheader()
        w.writerows(rows)
    print("\nDa ghi:", out)
    print("Chon: low = co tac dong nhe; medium = cau hinh NHE NHAT co 'DAT';"
          " high = manh hon medium nhung CPU VM van < 95%.")


if __name__ == "__main__":
    main()
