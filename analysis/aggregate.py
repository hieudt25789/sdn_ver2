#!/usr/bin/env python3
"""
Tong hop ket qua thuc nghiem (14/12) - Nguoi 3.

Doc results/runs_index.csv, lay cac luot LIVE + PASS (tu moc --since), tinh chi so
cho tung luot tu results.csv / flood/events.csv / telemetry.csv / events.csv, roi
gop theo (thuat toan, kich ban): trung binh, do lech chuan, so luot.

  python3 -s analysis/aggregate.py                       # mac dinh --since 2026-12-12T16:30
  python3 -s analysis/aggregate.py --since 2026-12-12T16:30 --last 3

Ket qua: results/summary/
  runs_metrics.csv   moi luot mot dong (de kiem tra / truy vet run_id)
  summary.csv        trung binh +- std theo algo x scenario
  summary.md         bang Markdown cho bao cao
  plot_<metric>.png  bieu do cot so sanh 4 thuat toan theo kich ban

Quy uoc chi so (ghi vao bao cao):
  success_pct        % phien delivered / tong phien
  rt_mean/p95/p99    RT (ms) chi tren phien delivered
  throughput         phien delivered / giay (tu phien dau den phien cuoi)
  jain               Jain tren so phien moi server (phien biet server_id)
  jain_w             Jain tren so phien / Wi (K2: 3:2:1) - "cong bang theo nang luc"
  flood_n            so phien BAT DAU trong luc co flood
  flood_fail_pct     % phien loi trong luc flood
  to_flooded_pct     % phien (biet server) vao server dang bi flood
  to_flooded_ub_pct  can tren: coi moi phien loi/unknown trong luc flood la vao
                     server bi flood ((hit + unknown) / (known + unknown))
  detection_s / recovery_s   theo dot flood (chi PACT co telemetry trang thai)
  outage_fail_pct    M8: % phien loi trong luc h4 tat
  outage_to_down_pct M8: % phien (biet server) vao h4 trong luc h4 tat
"""

import argparse
import importlib.util
import json
import math
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ALGO_ORDER = ["PACT", "LC", "RR", "WRR"]
SCEN_ORDER = ["M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8"]

# Nap analysis/statistics.py duoi ten khac (tranh trung module statistics cua Python)
_spec = importlib.util.spec_from_file_location("pact_stats", str(ROOT / "analysis" / "statistics.py"))
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

MODE_WEIGHTS = {
    "K2": {"h3": 3.0, "h4": 2.0, "h5": 1.0},
    "EQUAL": {"h3": 1.0, "h4": 1.0, "h5": 1.0},
    "K1": {"h3": 1.0, "h4": 1.0, "h5": 1.0},
}


def to_epoch(series):
    ts = pd.to_datetime(series, errors="coerce", utc=True)
    return (ts - pd.Timestamp("1970-01-01", tz="UTC")).dt.total_seconds()


def jain(values):
    values = [v for v in values if v is not None]
    if len(values) < 2 or sum(values) == 0:
        return None
    return sum(values) ** 2 / (len(values) * sum(v * v for v in values))


def nan_if_none(v):
    return float("nan") if v is None else v


def run_metrics(run_dir):
    run_dir = Path(run_dir)
    df = pd.read_csv(run_dir / "results.csv")
    df["phase"] = df["phase"].astype(str).str.strip()
    df["server_id"] = df["server_id"].astype(str).str.strip()
    df["epoch"] = to_epoch(df["timestamp"])
    known = ~df["server_id"].isin(["unknown", "nan", ""])
    ok = df["status"] == "delivered"

    cfg = {}
    if (run_dir / "config.json").exists():
        cfg = json.load(open(run_dir / "config.json", encoding="utf-8"))
    mode = (cfg.get("topology") or {}).get("MODE", "unknown")

    m = {"run_id": run_dir.name, "mode": mode,
         "git_commit": (cfg.get("git_commit") or "")[:8],
         "n_total": len(df)}

    m["success_pct"] = 100.0 * ok.sum() / len(df) if len(df) else float("nan")
    for st in ("timeout", "rejected", "refused"):
        m["{}_pct".format(st)] = 100.0 * (df["status"] == st).sum() / len(df) if len(df) else float("nan")

    rt = df.loc[ok, "rt_ms"]
    m["rt_mean"] = rt.mean() if len(rt) else float("nan")
    m["rt_p95"] = rt.quantile(0.95) if len(rt) else float("nan")
    m["rt_p99"] = rt.quantile(0.99) if len(rt) else float("nan")

    span = df["epoch"].max() - df["epoch"].min()
    m["throughput"] = ok.sum() / span if span and span > 0 else float("nan")

    counts = df.loc[known, "server_id"].value_counts()
    servers = ["h3", "h4", "h5"]
    m["jain"] = nan_if_none(jain([float(counts.get(s, 0)) for s in servers]))
    w = MODE_WEIGHTS.get(mode, MODE_WEIGHTS["EQUAL"])
    m["jain_w"] = nan_if_none(jain([float(counts.get(s, 0)) / w[s] for s in servers]))
    for s in servers:
        m["share_{}_pct".format(s)] = 100.0 * counts.get(s, 0) / counts.sum() if counts.sum() else float("nan")

    # ---------- Flood ----------
    floods = None
    fpath = run_dir / "flood" / "events.csv"
    if fpath.exists():
        floods = S.load_flood_events(str(fpath))
    telemetry = None
    tpath = run_dir / "telemetry.csv"
    if tpath.exists():
        try:
            telemetry = S.load_telemetry(str(tpath))
        except Exception:
            telemetry = None
        if telemetry is not None and len(telemetry) == 0:
            telemetry = None

    for k in ("flood_n", "flood_fail_pct", "to_flooded_pct", "to_flooded_ub_pct",
              "detection_s", "recovery_s"):
        m[k] = float("nan")

    if floods is not None and len(floods):
        ip_of = S.backend_ip_map()
        steps = S.flood_steps(floods)
        in_flood = pd.Series(False, index=df.index)
        hit = pd.Series(False, index=df.index)
        for target, start, end, _lvl in steps:
            win = (df["epoch"] >= start) & (df["epoch"] < end)
            in_flood |= win
            hit |= win & known & (df["server_id"].map(lambda x: ip_of.get(x, x)) == target)

        n = int(in_flood.sum())
        m["flood_n"] = n
        if n:
            unk = int((in_flood & ~known).sum())
            kn = int((in_flood & known).sum())
            h = int(hit.sum())
            m["flood_fail_pct"] = 100.0 * int((in_flood & ~ok).sum()) / n
            m["to_flooded_pct"] = 100.0 * h / kn if kn else float("nan")
            m["to_flooded_ub_pct"] = 100.0 * (h + unk) / (kn + unk) if (kn + unk) else float("nan")

        if telemetry is not None:
            rows = S.detection_recovery(telemetry, floods)
            dets = [r["detection_s"] for r in rows if r["detection_s"] is not None]
            recs = [r["recovery_s"] for r in rows if r["recovery_s"] is not None]
            m["detection_s"] = sum(dets) / len(dets) if dets else float("nan")
            m["recovery_s"] = sum(recs) / len(recs) if recs else float("nan")

    # ---------- M8: server tat ----------
    m["outage_fail_pct"] = float("nan")
    m["outage_to_down_pct"] = float("nan")
    epath = run_dir / "events.csv"
    if epath.exists():
        ev = pd.read_csv(epath)
        ev["epoch"] = to_epoch(ev["timestamp"])
        stops = ev[ev["event_type"] == "server_stop"]
        for _, st in stops.iterrows():
            target = str(st["target"])
            later = ev[(ev["event_type"] == "server_start") & (ev["target"] == target) &
                       (ev["epoch"] > st["epoch"])]
            end = later["epoch"].iloc[0] if len(later) else df["epoch"].max() + 1
            win = (df["epoch"] >= st["epoch"]) & (df["epoch"] < end)
            n = int(win.sum())
            if n:
                m["outage_fail_pct"] = 100.0 * int((win & ~ok).sum()) / n
                kn = int((win & known).sum())
                to_down = int((win & known & (df["server_id"] == target)).sum())
                m["outage_to_down_pct"] = 100.0 * to_down / kn if kn else float("nan")
    return m


METRICS = ["success_pct", "rt_mean", "rt_p95", "rt_p99", "throughput", "jain", "jain_w",
           "share_h3_pct", "share_h4_pct", "share_h5_pct",
           "flood_n", "flood_fail_pct", "to_flooded_pct", "to_flooded_ub_pct",
           "detection_s", "recovery_s", "outage_fail_pct", "outage_to_down_pct",
           "timeout_pct", "rejected_pct", "refused_pct"]

# Chi so dua vao bang chinh / bieu do cho tung kich ban
KEY_METRICS = {
    "M1": ["success_pct", "rt_mean", "rt_p95", "jain"],
    "M2": ["success_pct", "rt_mean", "rt_p95", "rt_p99", "jain_w"],
    "M3": ["success_pct", "rt_mean", "rt_p95", "rt_p99"],
    "M4": ["success_pct", "flood_fail_pct", "to_flooded_pct", "to_flooded_ub_pct", "rt_p95", "detection_s", "recovery_s"],
    "M5": ["success_pct", "flood_fail_pct", "to_flooded_pct", "to_flooded_ub_pct", "rt_p95", "detection_s", "recovery_s"],
    "M6": ["success_pct", "flood_fail_pct", "to_flooded_pct", "to_flooded_ub_pct", "rt_p95", "detection_s", "recovery_s"],
    "M7": ["success_pct", "flood_fail_pct", "to_flooded_pct", "to_flooded_ub_pct", "rt_p95", "rt_p99"],
    "M8": ["success_pct", "outage_fail_pct", "outage_to_down_pct", "rt_p95"],
}

PLOT_METRICS = {
    "success_pct": "Ti le thanh cong (%)",
    "rt_p95": "RT P95 (ms)",
    "flood_fail_pct": "Ti le loi trong luc flood (%)",
    "to_flooded_ub_pct": "Phien vao server bi flood - can tren (%)",
    "jain": "Jain index",
}


def fmt(mean, std, n):
    if mean is None or (isinstance(mean, float) and math.isnan(mean)):
        return "-"
    if n > 1 and std == std:
        return "{:.2f} ± {:.2f}".format(mean, std)
    return "{:.2f}".format(mean)


def main():
    p = argparse.ArgumentParser(description="Tong hop ket qua PACT-LB")
    p.add_argument("--index", default=str(ROOT / "results" / "runs_index.csv"))
    p.add_argument("--runs-dir", default=str(ROOT / "results" / "runs"))
    p.add_argument("--since", default="2026-12-12T16:30",
                   help="Chi lay luot bat dau tu moc nay (batch chinh thuc)")
    p.add_argument("--last", type=int, default=3,
                   help="Moi (algo, scenario) lay N luot PASS moi nhat (0 = tat ca)")
    p.add_argument("--out", default=str(ROOT / "results" / "summary"))
    args = p.parse_args()

    idx = pd.read_csv(args.index)
    idx = idx[(idx["mode"] == "live") & (idx["status"] == "PASS") &
              (idx["start"].astype(str) >= args.since)].copy()
    idx = idx.sort_values("start")
    if args.last > 0:
        idx = idx.groupby(["algo", "scenario"]).tail(args.last)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    rows = []
    for _, r in idx.iterrows():
        run_dir = Path(args.runs_dir) / r["run_id"]
        if not (run_dir / "results.csv").exists():
            print("Bo qua (thieu thu muc):", r["run_id"])
            continue
        try:
            m = run_metrics(run_dir)
        except Exception as exc:
            print("Loi khi doc", r["run_id"], ":", exc)
            continue
        m["algo"] = r["algo"]
        m["scenario"] = r["scenario"]
        rows.append(m)

    if not rows:
        print("Khong co luot nao phu hop.")
        return

    runs = pd.DataFrame(rows)
    cols = ["algo", "scenario", "run_id", "mode", "git_commit", "n_total"] + METRICS
    runs = runs[[c for c in cols if c in runs.columns]]
    runs.to_csv(out / "runs_metrics.csv", index=False)

    # ---------- Gop ----------
    g = runs.groupby(["algo", "scenario"])
    summary = g[METRICS].agg(["mean", "std"])
    summary.columns = ["{}_{}".format(a, b) for a, b in summary.columns]
    summary["n_runs"] = g.size()
    summary = summary.reset_index()
    summary.to_csv(out / "summary.csv", index=False)

    # ---------- So luot ----------
    print("\nSo luot PASS dung de tong hop (algo x scenario):")
    piv = runs.pivot_table(index="algo", columns="scenario", values="run_id", aggfunc="count").fillna(0).astype(int)
    print(piv.to_string())

    # ---------- Markdown ----------
    lines = ["# Tong hop ket qua PACT-LB", "",
             "Nguon: {} luot live PASS tu {} (moi cau hinh lay toi da {} luot moi nhat).".format(
                 len(runs), args.since, args.last or "tat ca"),
             "Gia tri: trung binh ± do lech chuan qua cac luot.", ""]
    for scen in [s for s in SCEN_ORDER if s in set(runs["scenario"])]:
        mets = KEY_METRICS.get(scen, ["success_pct", "rt_p95"])
        lines.append("## {}".format(scen))
        lines.append("")
        lines.append("| Thuat toan | n | " + " | ".join(mets) + " |")
        lines.append("|---|---|" + "---|" * len(mets))
        sub = summary[summary["scenario"] == scen]
        for algo in [a for a in ALGO_ORDER if a in set(sub["algo"])]:
            row = sub[sub["algo"] == algo].iloc[0]
            cells = [fmt(row["{}_mean".format(k)], row["{}_std".format(k)], row["n_runs"]) for k in mets]
            lines.append("| {} | {} | ".format(algo, int(row["n_runs"])) + " | ".join(cells) + " |")
        lines.append("")
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")

    # ---------- Bieu do ----------
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        algos = [a for a in ALGO_ORDER if a in set(runs["algo"])]
        for metric, label in PLOT_METRICS.items():
            scens = [s for s in SCEN_ORDER if s in set(runs["scenario"])
                     and runs.loc[runs["scenario"] == s, metric].notna().any()]
            if not scens:
                continue
            fig, ax = plt.subplots(figsize=(max(6, 1.4 * len(scens)), 4))
            width = 0.8 / max(1, len(algos))
            for i, algo in enumerate(algos):
                means, stds = [], []
                for s in scens:
                    v = runs[(runs["algo"] == algo) & (runs["scenario"] == s)][metric].dropna()
                    means.append(v.mean() if len(v) else 0)
                    stds.append(v.std() if len(v) > 1 else 0)
                xs = [j + (i - (len(algos) - 1) / 2) * width for j in range(len(scens))]
                ax.bar(xs, means, width, yerr=stds, capsize=3, label=algo)
            ax.set_xticks(range(len(scens)))
            ax.set_xticklabels(scens)
            ax.set_ylabel(label)
            ax.set_title(label + " theo kich ban")
            ax.legend()
            ax.grid(axis="y", alpha=0.3)
            fig.tight_layout()
            fig.savefig(out / "plot_{}.png".format(metric), dpi=150)
            plt.close(fig)
    except Exception as exc:
        print("Bo qua bieu do:", exc)

    print("\nDa ghi:", out)
    for f in ("runs_metrics.csv", "summary.csv", "summary.md"):
        print("  -", out / f)


if __name__ == "__main__":
    main()
