import os
import subprocess
import re
import time
import threading
from collections import deque

ALPHA = 0.3
WINDOW = 10
PROBE_INTERVAL = 1

BACKEND_IPS = ['10.0.0.3', '10.0.0.4', '10.0.0.5']

# Host Mininet dung de ping (chay trong namespace cua host nay qua mnexec).
# Dat PROBE_HOST="" de ping truc tiep tu namespace hien tai.
PROBE_HOST = os.getenv('PROBE_HOST', 'h1')

# get_metrics() tu khoi dong probe neu chua chay (tat bang PROBE_AUTOSTART=0).
AUTO_START = os.getenv('PROBE_AUTOSTART', '1') != '0'

# Kiem tra tang ung dung: thu mo ket noi TCP toi cong SMTP (25).
# ICMP ping chi thay host song; neu service SMTP chet ma host van ping duoc
# (kich ban M8) thi chi co TCP-check moi phat hien duoc -> danh dau unhealthy.
TCP_CHECK = os.getenv('PROBE_TCP_CHECK', '1') != '0'
TCP_PORT = int(os.getenv('PROBE_TCP_PORT', '25'))
TCP_FAIL_THRESHOLD = int(os.getenv('PROBE_TCP_FAILS', '3'))
TCP_TIMEOUT = float(os.getenv('PROBE_TCP_TIMEOUT', '1'))


# Bao ve du lieu dung chung giua cac worker va Controller.
_metrics_lock = threading.RLock()

# Quan ly vong doi cac worker.
_lifecycle_lock = threading.Lock()
_stop_event = threading.Event()
_workers = {}
# True khi stop_probes() duoc goi chu dong: get_metrics() khong tu bat lai.
_stopped_by_user = False


class ServerProbe:
    def __init__(self, ip):
        self.ip = ip
        self.rtt_ewma = None
        self.last_rtt = None
        self.probe_ok = False

        self.history = deque(maxlen=WINDOW)
        self.rtt_history = deque(maxlen=WINDOW)

        self.consecutive_loss = 0
        self.consecutive_ok = 0
        self._was_unhealthy = False

        # TCP-check (cong SMTP 25) de bat loi tang ung dung.
        self.tcp_ok = True
        self.consecutive_tcp_fail = 0

        self.last_ts = time.monotonic()

    def _ping_cmd(self):
        ping = ['ping', '-n', '-c', '1', '-W', '1', self.ip]

        if not PROBE_HOST:
            return ping

        # Tim tien trinh cua host Mininet (mac dinh h1) tai thoi diem ping.
        pid_result = subprocess.run(
            ['pgrep', '-f',
             f'^bash --norc --noediting -is mininet:{PROBE_HOST}$'],
            capture_output=True,
            text=True,
            timeout=1.0
        )

        host_pids = pid_result.stdout.strip().splitlines()
        if pid_result.returncode != 0 or not host_pids:
            return None

        # Chay ping trong network namespace cua host Mininet.
        return ['mnexec', '-a', host_pids[0].strip()] + ping

    def ping_once(self):
        try:
            cmd = self._ping_cmd()
            if cmd is None:
                return None

            out = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=3.0
            )

            if out.returncode != 0:
                return None

            match = re.search(r'time=([\d.]+)', out.stdout)
            return float(match.group(1)) if match else None

        except Exception as exc:
            print(f'[probe] ping error {self.ip}: {exc}')
            return None

    def _tcp_cmd(self):
        # bash /dev/tcp: return 0 neu cong 25 mo, != 0 neu refused/timeout.
        check = ['timeout', str(TCP_TIMEOUT), 'bash', '-c',
                 f'exec 3<>/dev/tcp/{self.ip}/{TCP_PORT}']

        if not PROBE_HOST:
            return check

        pid_result = subprocess.run(
            ['pgrep', '-f',
             f'^bash --norc --noediting -is mininet:{PROBE_HOST}$'],
            capture_output=True,
            text=True,
            timeout=1.0
        )

        host_pids = pid_result.stdout.strip().splitlines()
        if pid_result.returncode != 0 or not host_pids:
            return None

        return ['mnexec', '-a', host_pids[0].strip()] + check

    def tcp_once(self):
        try:
            cmd = self._tcp_cmd()
            if cmd is None:
                return None

            out = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=TCP_TIMEOUT + 2
            )
            return out.returncode == 0

        except Exception as exc:
            print(f'[probe] tcp error {self.ip}: {exc}')
            return False

    def tick(self):
        # Khong giu lock trong luc cho ping / tcp-check ket thuc.
        rtt = self.ping_once()
        tcp_ok = self.tcp_once() if TCP_CHECK else None

        with _metrics_lock:
            self.probe_ok = rtt is not None
            self.history.append(self.probe_ok)
            self.last_ts = time.monotonic()

            if self.probe_ok:
                self.last_rtt = rtt
                self.rtt_history.append(rtt)

                self.consecutive_ok += 1
                self.consecutive_loss = 0

                self.rtt_ewma = (
                    rtt if self.rtt_ewma is None
                    else ALPHA * rtt + (1 - ALPHA) * self.rtt_ewma
                )
            else:
                self.consecutive_loss += 1
                self.consecutive_ok = 0

            if TCP_CHECK:
                self.tcp_ok = bool(tcp_ok)
                if tcp_ok:
                    self.consecutive_tcp_fail = 0
                else:
                    self.consecutive_tcp_fail += 1

        return rtt

    @property
    def loss_pct(self):
        if not self.history:
            return 0.0

        return 100 * (1 - sum(self.history) / len(self.history))

    def state(self):
        # Service SMTP chet (cong 25 refused >= nguong) du host van ping duoc.
        tcp_down = TCP_CHECK and self.consecutive_tcp_fail >= TCP_FAIL_THRESHOLD

        # unhealthy: 3 probe mat lien tiep, Loss >= 80%, hoac cong 25 chet.
        if self.consecutive_loss >= 3 or self.loss_pct >= 80 or tcp_down:
            self._was_unhealthy = True
            return 'unhealthy'

        # Hoi phuc: 2 probe ICMP lien tiep OK va cong 25 da mo tro lai.
        if self._was_unhealthy:
            if self.consecutive_ok >= 2 and (not TCP_CHECK or self.tcp_ok):
                self._was_unhealthy = False
            else:
                return 'unhealthy'

        if self.loss_pct >= 20:
            return 'degraded'

        return 'healthy'


PROBES = {
    ip: ServerProbe(ip)
    for ip in BACKEND_IPS
}


def get_metrics():
    """
    Tra ve metrics theo interface.md.

    ts su dung time.monotonic().
    Cac worker va Controller doc du lieu thong qua cung mot lock.
    """
    if AUTO_START and not _stopped_by_user:
        start_probes()

    result = {}

    with _metrics_lock:
        for ip, probe in PROBES.items():
            result[ip] = {
                'rtt_ms': probe.last_rtt,
                'rtt_ewma': probe.rtt_ewma,
                'loss_pct': probe.loss_pct,
                'state': probe.state(),
                'ts': probe.last_ts,
                'rtt_history': list(probe.rtt_history),
                'probe_ok': probe.probe_ok,
                'tcp_ok': probe.tcp_ok,
            }

    return result


def _probe_worker(probe):
    """
    Worker rieng cho mot backend.

    Chu ky duoc tinh theo thoi diem bat dau hai lan ping lien tiep,
    khong phu thuoc vao thoi gian ping cua backend khac.
    """
    while not _stop_event.is_set():
        cycle_start = time.monotonic()

        try:
            probe.tick()
        except Exception as exc:
            print(f'[probe] loi ping {probe.ip}: {exc}')

        elapsed = time.monotonic() - cycle_start
        wait_time = max(0, PROBE_INTERVAL - elapsed)

        if _stop_event.wait(wait_time):
            break


def start_probes():
    """
    Khoi dong mot worker cho moi backend.

    Goi nhieu lan khong tao worker trung lap.
    """
    global _workers, _stopped_by_user

    with _lifecycle_lock:
        _stopped_by_user = False

        if any(worker.is_alive() for worker in _workers.values()):
            return

        _stop_event.clear()
        _workers = {}

        for ip, probe in PROBES.items():
            worker = threading.Thread(
                target=_probe_worker,
                args=(probe,),
                name=f'probe-{ip}',
                daemon=True
            )

            _workers[ip] = worker
            worker.start()

        print(f'[probe] started {len(_workers)} backend workers')


def stop_probes():
    """
    Yeu cau cac worker dung va cho worker ket thuc.
    """
    global _stopped_by_user

    with _lifecycle_lock:
        _stopped_by_user = True
        _stop_event.set()
        workers = list(_workers.values())

    for worker in workers:
        worker.join(timeout=PROBE_INTERVAL + 2)

    with _lifecycle_lock:
        workers_to_keep = {
            ip: worker
            for ip, worker in _workers.items()
            if worker.is_alive()
        }

        _workers.clear()
        _workers.update(workers_to_keep)

    print('[probe] stop requested')


if __name__ == '__main__':
    start_probes()

    try:
        input('Probe dang chay, nhan Enter de dung...\n')
    finally:
        stop_probes()
