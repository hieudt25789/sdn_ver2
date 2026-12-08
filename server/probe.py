import subprocess, re, time, threading
from collections import deque

ALPHA = 0.3          # he so EWMA: RTT(t) = 0.3*ping(t) + 0.7*RTT(t-1)
WINDOW = 10          # so probe gan nhat de tinh Loss va do dai rtt_history
PROBE_INTERVAL = 1   # giay, giua 2 lan ping moi server

class ServerProbe:
    def __init__(self, ip):
        self.ip = ip
        self.rtt_ewma = None
        self.last_rtt = None
        self.probe_ok = False
        self.history = deque(maxlen=WINDOW)       # True=OK, False=mat goi (de tinh loss_pct)
        self.rtt_history = deque(maxlen=WINDOW)   # chi luu RTT THANH CONG, cu -> moi (theo interface.md)
        self.consecutive_loss = 0
        self.consecutive_ok = 0
        self._was_unhealthy = False
        self.last_ts = time.monotonic()  # BAT BUOC dung monotonic, khong dung time.time() (muc 5.4 interface.md)

    def ping_once(self):
        try:
            out = subprocess.run(
                ['ping', '-c', '1', '-W', '1', self.ip],
                capture_output=True, text=True, timeout=1.5)
            m = re.search(r'time=([\d.]+)', out.stdout)
            return float(m.group(1)) if m else None
        except Exception:
            return None

    def tick(self):
        rtt = self.ping_once()
        self.probe_ok = rtt is not None
        self.history.append(self.probe_ok)
        self.last_ts = time.monotonic()
        if self.probe_ok:
            self.last_rtt = rtt
            self.rtt_history.append(rtt)
            self.consecutive_ok += 1
            self.consecutive_loss = 0
            self.rtt_ewma = rtt if self.rtt_ewma is None else ALPHA * rtt + (1 - ALPHA) * self.rtt_ewma
        else:
            self.consecutive_loss += 1
            self.consecutive_ok = 0
        return rtt

    @property
    def loss_pct(self):
        if not self.history:
            return 0.0
        return 100 * (1 - sum(self.history) / len(self.history))

    def state(self):
        # unhealthy: 3 probe mat lien tiep hoac Loss >= 80%
        if self.consecutive_loss >= 3 or self.loss_pct >= 80:
            self._was_unhealthy = True
            return 'unhealthy'
        # hoi phuc tu unhealthy chi khi 2 probe lien tiep OK
        if self._was_unhealthy:
            if self.consecutive_ok >= 2:
                self._was_unhealthy = False
            else:
                return 'unhealthy'
        if self.loss_pct >= 20:
            return 'degraded'
        return 'healthy'


PROBES = {ip: ServerProbe(ip) for ip in ['10.0.0.3', '10.0.0.4', '10.0.0.5']}


def get_metrics():
    """Dung dinh dang interface.md chinh thuc (Nguoi 1 goi truc tiep ham nay)."""
    result = {}
    for ip, p in PROBES.items():
        result[ip] = {
            'rtt_ms': p.last_rtt,
            'rtt_ewma': p.rtt_ewma,
            'loss_pct': p.loss_pct,
            'state': p.state(),
            'ts': p.last_ts,                     # time.monotonic()
            'rtt_history': list(p.rtt_history),  # cu -> moi
            'probe_ok': p.probe_ok,
        }
    return result


def _run_forever():
    while True:
        for p in PROBES.values():
            try:
                p.tick()
            except Exception as e:
                print(f'[probe] loi ping {p.ip}: {e}')
        time.sleep(PROBE_INTERVAL)


if __name__ == '__main__':
    t = threading.Thread(target=_run_forever, daemon=True)
    t.start()
    input('probe.py dang chay nen, nhan Enter de dung...\n')
