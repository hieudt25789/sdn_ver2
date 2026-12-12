import subprocess
import time
import csv
import os
import shutil
import signal

# Muc flood: (nhip gui, kich thuoc goi byte).
#   'uN'    = hping3 -i uN (N micro-giay giua 2 goi), 'flood' = hping3 --flood.
# Chot ngay 12/12 bang scripts/calibrate_flood.py (K2: link h3 30 Mbit/s,
# goi 1400 B ~ 11,2 kbit -> 30 Mbit/s ~ 2700 goi/s ~ u370):
#   low    ~0,75x bang thong h3: RTT tang nhe, chua mat goi
#   medium ~1,9x  bang thong h3: hang doi day -> mat goi -> degraded
#   high   toi da (--flood)
# Ghi de khi hieu chinh: FLOOD_LEVELS="low=u500:1400,medium=u200:1400,high=flood:1400"
LEVELS = {
    'low': ('u100', 1400),     # do 11/12: RTT x77, Loss 1%
    'medium': ('flood', 700),  # do 11/12: RTT x248, Loss 50%
    'high': ('flood', 1400),   # do 11/12: RTT x453, Loss 75%
}


def load_levels():
    levels = dict(LEVELS)
    override = os.getenv('FLOOD_LEVELS', '').strip()
    if override:
        for part in override.split(','):
            name, spec = part.split('=')
            mode, size = spec.split(':')
            levels[name.strip()] = (mode.strip(), int(size))
    return levels


def _raise_exit(signum, frame):
    # SIGTERM/SIGINT -> SystemExit de khoi finally chay: dung hping3 va
    # van ghi flood_end (truoc day bi kill thi mat moc flood_end).
    raise SystemExit(128 + signum)


def run_flood(target, level, duration, size=None, events_csv=None):
    if events_csv is None:
        events_csv = os.getenv('FLOOD_EVENTS_CSV', 'events.csv')

    levels = load_levels()
    if level not in levels:
        raise ValueError(f"level khong hop le: {level}")

    # hping3 can quyen root va phai co san tren host chay flood.
    if shutil.which('hping3') is None:
        raise RuntimeError("Khong tim thay hping3 (cai: sudo apt install hping3)")

    mode, level_size = levels[level]
    if size is None:
        size = level_size

    # Lenh co ban: ICMP, kich thuoc du lieu = size byte.
    cmd = ['hping3', '--icmp', '-d', str(size)]

    if mode == 'flood':
        # --flood: gui nhanh nhat co the, KHONG kem -i.
        cmd.append('--flood')
    else:
        # -i uX: cho X micro-giay giua 2 goi.
        cmd += ['-i', mode]

    cmd.append(target)
    print('[flood] {} level={} mode={} size={} duration={}s'.format(
        target, level, mode, size, duration), flush=True)

    signal.signal(signal.SIGTERM, _raise_exit)
    signal.signal(signal.SIGINT, _raise_exit)

    # Bo stdout/stderr cua hping3 de khong lam day terminal.
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )

    start_ts = time.time()
    log_event(events_csv, 'flood_start', target, level, start_ts)

    try:
        time.sleep(duration)
    finally:
        # Dang don dep: bo qua SIGTERM/SIGINT tiep theo, neu khong SystemExit
        # moi se cat ngang finally (mat flood_end, sot hping3).
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        proc.terminate()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

        # Trong finally: ghi flood_end ca khi bi dung som (SIGTERM).
        end_ts = time.time()
        log_event(events_csv, 'flood_end', target, level, end_ts)


def log_event(path, event_type, target, level, ts):
    new_file = not os.path.exists(path)

    with open(path, 'a', newline='') as f:
        writer = csv.writer(f)

        if new_file:
            writer.writerow(['ts', 'event_type', 'target', 'level'])

        writer.writerow([ts, event_type, target, level])


if __name__ == '__main__':
    import sys

    if len(sys.argv) < 4:
        print("Dung: sudo python3 flood.py <target> <low|medium|high> <duration_giay> [size_byte]")
        print("File su kien: bien moi truong FLOOD_EVENTS_CSV (mac dinh ./events.csv)")
        sys.exit(1)

    size = int(sys.argv[4]) if len(sys.argv) > 4 else None
    run_flood(sys.argv[1], sys.argv[2], float(sys.argv[3]), size=size)
