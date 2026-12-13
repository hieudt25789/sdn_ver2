import subprocess
import time
import csv
import os
import shutil
import signal

# Muc flood: (che do, kich thuoc goi byte). Che do:
#   'bwN'   = hping3 --flood, NHUNG gioi han link cua host flood (h2) o N Mbit/s
#             -> cuong do flood do BANG THONG quyet dinh, khong phu thuoc CPU VM.
#   'flood' = hping3 --flood (nhanh nhat CPU cho phep - phu thuoc toc do VM!)
#   'uN'    = hping3 -i uN (N micro-giay giua 2 goi; hping3 khong giu nhip chinh xac)
#
# Do 13/12: 'flood:700' cho Loss 56% khi do rieng nhung chi 10-20% khi chay cung tai
# thu (CPU bi chia) -> detection 5-50 s. 'flood:1400' bi gioi han boi link h2 100 Mbit/s
# nen on dinh (~74% ca 12/12 va 13/12). Vi vay moi muc dung goi 1400 B va dat cuong do
# bang bang thong h2. Voi K2 (h3 30 Mbit/s), Loss ly thuyet ~ 1 - 30/N:
#   low    bw27  (~0,9x h3) : RTT tang, gan nhu khong mat goi -> h3 van healthy
#   medium bw50  (~1,7x h3) : Loss ~40%  -> degraded on dinh
#   high   bw95  (~3,2x h3) : Loss ~68%  -> degraded/unhealthy
# Ghi de khi hieu chinh: FLOOD_LEVELS="low=bw27:1400,medium=bw50:1400,high=bw95:1400"
LEVELS = {
    'low': ('bw27', 1400),      # do 13/12: RTT x15, Loss 0%
    'medium': ('bw38', 1400),   # do 13/12 (co tai thu): Loss 52%
    'high': ('bw95', 1400),     # do 13/12: Loss 73%
}


def _iface():
    """Card mang cua host flood trong namespace Mininet (vd h2-eth0)."""
    names = [n for n in os.listdir('/sys/class/net') if n != 'lo']
    eth = [n for n in names if '-eth' in n]
    return (eth or names)[0]


def _htb_rate(iface):
    """Toc do hien tai cua class 5:1 (TCLink tao: htb root 5:0, class 5:1)."""
    out = subprocess.run(['tc', 'class', 'show', 'dev', iface],
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        if 'class htb 5:1' in line and ' rate ' in line:
            return line.split(' rate ')[1].split()[0]
    return None


def _set_htb_rate(iface, rate):
    r = subprocess.run(['tc', 'class', 'change', 'dev', iface, 'parent', '5:0',
                        'classid', '5:1', 'htb', 'rate', rate, 'burst', '15k'],
                       capture_output=True, text=True)
    return r.returncode == 0, r.stderr.strip()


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
    old_rate = None
    if size is None:
        size = level_size

    # Lenh co ban: ICMP, kich thuoc du lieu = size byte.
    cmd = ['hping3', '--icmp', '-d', str(size)]

    shaped = None   # (iface, toc do cu) neu da doi bang thong link
    if mode.startswith('bw'):
        iface = _iface()
        old_rate = _htb_rate(iface)
        if old_rate is None:
            raise RuntimeError("Khong thay class htb 5:1 tren {} (link khong phai TCLink?)".format(iface))
        ok, err = _set_htb_rate(iface, '{}Mbit'.format(mode[2:]))
        if not ok:
            raise RuntimeError("tc class change that bai: " + err)
        shaped = (iface, '{}Mbit'.format(mode[2:]))
        cmd.append('--flood')
    elif mode == 'flood':
        # --flood: gui nhanh nhat co the, KHONG kem -i.
        cmd.append('--flood')
    else:
        # -i uX: cho X micro-giay giua 2 goi.
        cmd += ['-i', mode]

    cmd.append(target)
    print('[flood] {} level={} mode={} size={} duration={}s{}'.format(
        target, level, mode, size, duration,
        ' | {} htb {} -> {}'.format(shaped[0], old_rate, shaped[1]) if shaped else ''),
        flush=True)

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

        # Tra bang thong link ve muc goc cua topology (h2: 100 Mbit/s), CHI KHI
        # chua ai doi tiep: o M5 buoc sau (medium) da dat toc do moi truoc khi
        # buoc truoc (low) don dep xong -> khong duoc ghi de len.
        if shaped and _htb_rate(shaped[0]) == shaped[1]:
            _set_htb_rate(shaped[0], os.getenv('FLOOD_HOST_BASE_RATE', '100Mbit'))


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
