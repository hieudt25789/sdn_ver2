#!/usr/bin/env python3
"""Ve lai cac hinh trong bao cao PACT-LB tu du lieu goc.

Hinh 1  fig1_arch.png     : so do kien truc (ve theo cau hinh topology, khong dung so lieu do)
Hinh 2  fig2_flooded.png  : % phien vao server bi flood (M4-M7), cot to_flooded_ub_pct
                            trong results/summary/summary.csv (do analysis/aggregate.py tao)
Hinh 3  fig3_flows.png    : so flow tren switch s1 trong mot luot M4 cua PACT va RR,
                            tu results/flows_PACT.txt va results/flows_RR.txt
                            (moi dong: "HH:MM:SS <so dong cua ovs-ofctl dump-flows s1>")

Vi du:
  python3 analysis/report_figures.py \
      --summary results/summary/summary.csv \
      --flows-pact results/flows_PACT.txt --pact-run run_20261213_162632_PACT_M4 \
      --flows-rr results/flows_RR.txt --rr-run run_20261213_163753_RR_M4 \
      --out results/report_figs
"""
import argparse
import csv
import datetime as dt
import os
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

ALGOS = ["PACT", "LC", "RR", "WRR"]
LABEL = {"PACT": "PACT", "LC": "LC", "RR": "RR", "WRR": "WRR"}
COLORS = {"PACT": "#257de0", "LC": "#5a5a5a", "RR": "#8c8c8c", "WRR": "#bdbdbd"}
BLUE, INK, QUIET = "#257de0", "#191919", "#666666"
WIDTH_IN = 3.1          # do rong mot cot cua mau ECIT
WARMUP_S = 12           # run_experiment.sh chay warm-up 12 s truoc kich ban

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["Liberation Serif", "Times New Roman", "DejaVu Serif"],
    "font.size": 8,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": QUIET, "xtick.color": "#444444", "ytick.color": "#444444",
})


def vn(x, nd=1):
    """So kieu Viet Nam: dau phay thap phan."""
    return ("{:.%df}" % nd).format(x).replace(".", ",")


# ---------------------------------------------------------------- Hinh 1
def fig_arch(out):
    fig, ax = plt.subplots(figsize=(WIDTH_IN, 2.3), dpi=300)
    ax.set_xlim(0, 100)
    ax.set_ylim(4, 78)
    ax.axis("off")

    def box(x, y, w, h, t1, t2=None, hl=False):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.2,rounding_size=1.5",
                                    fc="#e6f0fb" if hl else "white",
                                    ec=BLUE if hl else "#555555", lw=1.0 if hl else 0.7))
        ax.text(x + w / 2, y + h / 2 + (2.4 if t2 else 0), t1, ha="center", va="center",
                fontsize=6.3, weight="bold", color=INK)
        if t2:
            ax.text(x + w / 2, y + h / 2 - 2.7, t2, ha="center", va="center",
                    fontsize=5.6, color=INK if hl else QUIET)

    box(25, 64, 50, 12, "Ryu Controller (PACT-LB)", "chọn server · NAT VIP · probe 1 s")
    box(40, 36, 22, 11, "Switch s1", "Open vSwitch")
    box(0.3, 48, 33, 12, "h1: client", "SMTP → VIP:25, probe")
    box(0.3, 24, 33, 12, "h2: nguồn flood", "hping3 27/38/95 Mbit/s", hl=True)
    box(71, 50, 28.5, 11, "h3: mail server", "30 Mbit/s · W = 3", hl=True)
    box(71, 35, 28.5, 11, "h4: mail server", "20 Mbit/s · W = 2")
    box(71, 20, 28.5, 11, "h5: mail server", "10 Mbit/s · W = 1")
    a = dict(arrowstyle="-|>", color="#555555", lw=0.7, mutation_scale=7)
    ax.annotate("", (51, 47.6), (51, 63.4), arrowprops=dict(a, linestyle=(0, (3, 2))))
    ax.text(49.5, 55, "OpenFlow 1.3", fontsize=5.6, color=QUIET, ha="right")
    ax.annotate("", (39.4, 44), (33.9, 51), arrowprops=a)
    ax.annotate("", (70.4, 40.5), (62.6, 41.5), arrowprops=a)
    ax.annotate("", (70.4, 25.5), (59, 35.4), arrowprops=a)
    fa = dict(arrowstyle="-|>", color=BLUE, lw=1.1, mutation_scale=8)
    ax.annotate("", (39.4, 39), (33.9, 31), arrowprops=fa)
    ax.annotate("", (70.4, 54), (62.6, 45), arrowprops=fa)
    ax.text(0.5, 15, "Mũi tên xanh: ping flood từ h2 vào IP thật của h3 (M4)", fontsize=5.8, color=BLUE)
    ax.text(0.5, 8.5, "VIP 10.0.0.100 · hàng đợi link server 50 gói · K2: CPU 0,3/0,2/0,1",
            fontsize=5.8, color=QUIET)
    path = os.path.join(out, "fig1_arch.png")
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    return path


# ---------------------------------------------------------------- Hinh 2
def read_summary(path, metric, scenarios):
    data = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            if r["scenario"] in scenarios and r["algo"] in ALGOS:
                m = r.get(metric + "_mean", "")
                s = r.get(metric + "_std", "")
                data[(r["scenario"], r["algo"])] = (float(m) if m else float("nan"),
                                                    float(s) if s else 0.0)
    return data


def fig_flooded(summary, out, scenarios=("M4", "M5", "M6", "M7")):
    d = read_summary(summary, "to_flooded_ub_pct", scenarios)
    fig, ax = plt.subplots(figsize=(WIDTH_IN, 2.1), dpi=300)
    bw = 0.19
    print("Hinh 2 - to_flooded_ub_pct (mean, std) tu", summary)
    for i, s in enumerate(scenarios):
        for j, a in enumerate(ALGOS):
            if (s, a) not in d:
                continue
            v, sd = d[(s, a)]
            print("  {} {:5s} {:6.2f} {:6.2f}".format(s, a, v, sd))
            x = i + (j - 1.5) * (bw + 0.02)
            ax.bar(x, v, bw, color=COLORS[a], label=LABEL[a] if i == 0 else None, zorder=2)
            ax.errorbar(x, v, yerr=[[min(sd, v)], [sd]], color="#333333", lw=0.6, capsize=1.5, zorder=3)
            if a == "PACT":
                ax.text(x, v + sd + 1.2, vn(v), ha="center", fontsize=6.3, color=INK, weight="bold")
    ax.axhline(100 / 3, color="#444444", lw=0.6, ls=(0, (3, 2)), zorder=1)
    ax.text(len(scenarios) - 0.45, 34.3, "1/3", fontsize=6.5, color=QUIET, ha="right")
    ax.set_xticks(range(len(scenarios)))
    ax.set_xticklabels(scenarios, fontsize=8)
    ax.set_ylabel("% phiên vào server bị flood")
    ax.set_ylim(0, 52)
    ax.yaxis.grid(True, color="#e6e6e6", lw=0.5, zorder=0)
    ax.tick_params(length=2)
    ax.legend(ncol=4, fontsize=6.8, frameon=False, loc="upper center",
              bbox_to_anchor=(0.5, 1.16), handlelength=1, columnspacing=1)
    path = os.path.join(out, "fig2_flooded.png")
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    return path


# ---------------------------------------------------------------- Hinh 3
def run_start(run_id):
    """run_20261213_162632_PACT_M4 -> 16:26:32 + warm-up."""
    m = re.match(r"run_\d{8}_(\d{6})_", run_id)
    if not m:
        raise SystemExit("Khong doc duoc gio bat dau tu run id: " + run_id)
    t = dt.datetime.strptime(m.group(1), "%H%M%S")
    return t + dt.timedelta(seconds=WARMUP_S)


def read_flows(path, t0):
    pts = []
    with open(path) as f:
        for line in f:
            p = line.split()
            if len(p) != 2:
                continue
            t = dt.datetime.strptime(p[0], "%H:%M:%S")
            # dump-flows in 1 dong tieu de truoc cac flow
            pts.append(((t - t0).total_seconds(), int(p[1]) - 1))
    return pts


def fig_flows(flows_pact, pact_run, flows_rr, rr_run, out, flood=(30, 90)):
    series = [("RR", read_flows(flows_rr, run_start(rr_run)), "#6b6b6b"),
              ("PACT", read_flows(flows_pact, run_start(pact_run)), BLUE)]
    fig, ax = plt.subplots(figsize=(WIDTH_IN, 1.85), dpi=300)
    print("Hinh 3 - so flow (giay, flow):")
    ymax = 0
    for name, s, c in series:
        print("  {:5s} {}".format(name, s))
        ax.plot([a for a, _ in s], [b for _, b in s], color=c, lw=1.4, marker="o", ms=2.5, zorder=3)
        ax.text(s[-1][0] + 3, s[-1][1], LABEL[name], color=INK, fontsize=7, va="center", weight="bold")
        ymax = max(ymax, max(b for _, b in s))
    top = ymax * 1.07
    ax.axvspan(flood[0], flood[1], color=BLUE, alpha=0.07, lw=0, zorder=0)
    ax.text(sum(flood) / 2, top * 0.88, "flood h3", ha="center", fontsize=6.5, color=QUIET)
    ax.set_xlabel("Thời gian từ đầu kịch bản M4 (s)")
    ax.set_ylabel("Số flow trên s1")
    ax.set_xlim(0, max(a for _, s, _ in series for a, _ in s) + 15)
    ax.set_ylim(0, top)
    ax.yaxis.grid(True, color="#e6e6e6", lw=0.5)
    ax.tick_params(length=2)
    path = os.path.join(out, "fig3_flows.png")
    fig.savefig(path, bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary", default="results/summary/summary.csv")
    ap.add_argument("--flows-pact", default="results/flows_PACT.txt")
    ap.add_argument("--pact-run", default="run_20261213_162632_PACT_M4")
    ap.add_argument("--flows-rr", default="results/flows_RR.txt")
    ap.add_argument("--rr-run", default="run_20261213_163753_RR_M4")
    ap.add_argument("--out", default="results/report_figs")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    made = [fig_arch(args.out)]
    if os.path.exists(args.summary):
        made.append(fig_flooded(args.summary, args.out))
    else:
        print("Bo qua Hinh 2: khong thay", args.summary)
    if os.path.exists(args.flows_pact) and os.path.exists(args.flows_rr):
        made.append(fig_flows(args.flows_pact, args.pact_run, args.flows_rr, args.rr_run, args.out))
    else:
        print("Bo qua Hinh 3: thieu file flows")
    print("Da tao:", *made, sep="\n  ")


if __name__ == "__main__":
    main()
