"""
PACT-LB SMTP mail load generator (Nguoi 3).

Thay doi so voi ban truoc:
- Chay theo thoi luong (--duration) va bieu do toc do (--rate-profile),
  khong chi theo so thu co dinh -> tai keo dai suot timeline.
- Payload sinh luc gui (moi thu co seed rieng) -> khong ton RAM, van tat dinh.
- phase tinh cho TUNG thu theo thoi diem bat dau phien so voi cua so flood
  (--flood-window START END, tinh bang giay ke tu luc bat dau tai).
- timestamp trong CSV = thoi diem BAT DAU phien (UTC ISO).
- smtp_stage = buoc SMTP cuoi cung da toi (connect/ehlo/mail/rcpt/data/done).
- --output de ghi thang vao thu muc cua lan chay.
- SIGTERM/SIGINT: ngung gui thu moi, doi cac phien dang chay ket thuc roi thoat.
"""

import argparse
import hashlib
import json
import random
import signal
import smtplib
import socket
import string
import sys
import threading
import time

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]

sys.path.insert(0, str(PROJECT_ROOT / "logging"))
from csv_logger import CSVLogger  # noqa: E402


SMALL_ALPHABET = string.ascii_letters + string.digits + " "

STOP_EVENT = threading.Event()


@dataclass
class MailJob:
    request_id: int
    mail_type: str
    msg_size_bytes: int
    seed: int
    offset_s: float          # thoi diem gui du kien, tinh tu luc bat dau tai


# ----------------------------------------------------------------------
# Cau hinh va lich gui
# ----------------------------------------------------------------------

def load_config():
    with open(PROJECT_ROOT / "config" / "config.yaml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def parse_rate_profile(text, default_rate):
    """
    "0:5,30:25,60:5" -> [(0.0, 5.0), (30.0, 25.0), (60.0, 5.0)]
    Toc do (thu/giay) ap dung tu moc thoi gian do cho toi moc tiep theo.
    """
    if not text:
        return [(0.0, float(default_rate))]

    profile = []
    for part in text.split(","):
        t, r = part.split(":")
        profile.append((float(t), float(r)))

    profile.sort()
    if profile[0][0] != 0:
        profile.insert(0, (0.0, float(default_rate)))

    for _, r in profile:
        if r <= 0:
            raise ValueError("rate trong --rate-profile phai > 0")

    return profile


def build_schedule(profile, duration, burst):
    """
    Danh sach thoi diem gui (giay). 'burst' thu dau gui ngay t=0,
    sau do gui deu theo toc do cua doan hien tai cho toi het duration.
    """
    offsets = [0.0] * burst
    t = 0.0
    idx = 0

    while True:
        while idx + 1 < len(profile) and t >= profile[idx + 1][0]:
            idx += 1

        t += 1.0 / profile[idx][1]
        if t >= duration:
            break
        offsets.append(round(t, 6))

    return offsets


def generate_jobs(config, offsets, seed, attachment_pct):
    """Sinh danh sach thu tat dinh theo seed. Chua sinh payload."""
    msg_cfg = config["load_generator"]["message"]
    rng = random.Random(seed)

    count = len(offsets)
    attachment_count = round(count * attachment_pct / 100)
    mail_types = ["attachment"] * attachment_count + ["small"] * (count - attachment_count)
    rng.shuffle(mail_types)

    jobs = []
    for request_id, (mail_type, offset) in enumerate(zip(mail_types, offsets), start=1):
        size_cfg = msg_cfg[mail_type]
        size = rng.randint(size_cfg["min_size_bytes"], size_cfg["max_size_bytes"])
        jobs.append(MailJob(
            request_id=request_id,
            mail_type=mail_type,
            msg_size_bytes=size,
            seed=seed * 1_000_003 + request_id,
            offset_s=offset,
        ))

    return jobs


def plan_hash(jobs):
    """Hash cua ca chuoi thu: cung seed + cung tham so -> cung hash."""
    data = json.dumps([asdict(j) for j in jobs], sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


def make_payload(job):
    rng = random.Random(job.seed)
    if job.mail_type == "small":
        return "".join(rng.choices(SMALL_ALPHABET, k=job.msg_size_bytes)).encode("ascii")
    n = job.msg_size_bytes
    return rng.getrandbits(8 * n).to_bytes(n, "little") if n > 0 else b""


def phase_of(offset, windows):
    """before: truoc flood dau tien; during: nam trong mot cua so flood; after: con lai."""
    if not windows:
        return "before"
    for start, end in windows:
        if start <= offset < end:
            return "during"
    if offset < windows[0][0]:
        return "before"
    return "after"


# ----------------------------------------------------------------------
# Gui mot thu
# ----------------------------------------------------------------------

def build_email(job, payload, sender, recipient):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = "PACT-LB test mail {}".format(job.request_id)
    msg["X-Request-ID"] = str(job.request_id)
    msg["X-Mail-Type"] = job.mail_type
    msg["X-Payload-SHA256"] = hashlib.sha256(payload).hexdigest()

    if job.mail_type == "small":
        msg.set_content(payload.decode("ascii"))
    else:
        msg.set_content("PACT-LB test email with attachment. Request ID: {}".format(job.request_id))
        msg.add_attachment(payload, maintype="application", subtype="octet-stream",
                           filename="attachment_{}.bin".format(job.request_id))
    return msg


def parse_server_id(banner):
    """Banner SMTP: '220 <hostname> PACT-LB <server_id>' -> server_id."""
    if isinstance(banner, bytes):
        banner = banner.decode("utf-8", "replace")
    if "PACT-LB" in banner:
        tail = banner.split("PACT-LB", 1)[1].split()
        if tail:
            return tail[0]
    return "unknown"


def send_one(job, args):
    start_wall = time.time()
    start = time.monotonic()
    server_id = "unknown"
    stage = "connect"
    status = "delivered"
    error = ""

    smtp = None
    try:
        payload = make_payload(job)
        msg = build_email(job, payload, args.sender, args.recipient)

        smtp = smtplib.SMTP(timeout=args.timeout)
        code, banner = smtp.connect(args.host, args.port)
        server_id = parse_server_id(banner)

        stage = "ehlo"
        smtp.ehlo_or_helo_if_needed()

        stage = "mail"
        code, resp = smtp.mail(args.sender)
        if code != 250:
            raise smtplib.SMTPSenderRefused(code, resp, args.sender)

        stage = "rcpt"
        code, resp = smtp.rcpt(args.recipient)
        if code not in (250, 251):
            raise smtplib.SMTPRecipientsRefused({args.recipient: (code, resp)})

        stage = "data"
        smtp.data(msg.as_bytes())

        stage = "done"

    except (socket.timeout, TimeoutError):
        status, error = "timeout", "SMTP timeout"
    except smtplib.SMTPConnectError as exc:
        # Server tra banner khac 220 (vd 421: qua gioi han phien) -> bi tu choi.
        status, error = "rejected", "connect {}".format(exc.smtp_code)
    except smtplib.SMTPResponseException as exc:
        # 4xx/5xx o MAIL/RCPT/DATA (vd 421, 451, 550).
        status, error = "rejected", "{} {}".format(exc.smtp_code, stage)
    except smtplib.SMTPRecipientsRefused as exc:
        status, error = "rejected", str(exc)
    except smtplib.SMTPServerDisconnected as exc:
        # smtplib bien socket timeout khi cho phan hoi thanh
        # SMTPServerDisconnected("Connection unexpectedly closed: timed out")
        # -> do la TIMEOUT, khong phai server tu choi.
        if "timed out" in str(exc).lower():
            status, error = "timeout", "timed out at {}".format(stage)
        else:
            # Server dong ket noi giua chung (vd vuot gioi han phien, bi kill).
            status, error = "refused", "disconnected at {}".format(stage)
    except (ConnectionRefusedError, OSError) as exc:
        # TCP khong noi duoc: server tat, khong co duong di.
        status, error = "refused", str(exc)
    except smtplib.SMTPException as exc:
        status, error = "rejected", str(exc)
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:
                try:
                    smtp.close()
                except Exception:
                    pass

    return {
        "request_id": job.request_id,
        "start_wall": start_wall,
        "status": status,
        "smtp_stage": stage,
        "msg_size_bytes": job.msg_size_bytes,
        "rt_ms": (time.monotonic() - start) * 1000,
        "server_id": server_id,
        "error": error,
    }


# ----------------------------------------------------------------------
# Vong gui
# ----------------------------------------------------------------------

def install_signal_handlers():
    def handler(signum, frame):
        STOP_EVENT.set()
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def run_sender(jobs, args, windows):
    print("\nTarget: {}:{} | clients={} | algo={} | scenario={} | run_id={}".format(
        args.host, args.port, args.clients, args.algo, args.scenario, args.run_id))
    print("Flood windows (s):", windows or "none")

    csv_logger = CSVLogger(args.output)
    counts = {"delivered": 0, "rejected": 0, "refused": 0, "timeout": 0}
    submitted = 0
    t0 = time.monotonic()

    def write(result, job):
        offset = result["start_wall"] - t0_wall
        csv_logger.log({
            "timestamp": datetime.fromtimestamp(result["start_wall"], timezone.utc).isoformat(),
            "algo": args.algo,
            "scenario": args.scenario,
            "run_id": args.run_id,
            "request_id": result["request_id"],
            "server_id": result["server_id"],
            "status": result["status"],
            "rt_ms": round(result["rt_ms"], 3),
            "smtp_stage": result["smtp_stage"],
            "msg_size_bytes": result["msg_size_bytes"],
            "phase": phase_of(offset, windows),
        })
        counts[result["status"]] += 1
        if result["error"] and args.verbose:
            print("  ID={} {} {}".format(result["request_id"], result["status"], result["error"]))

    t0_wall = time.time()
    try:
        with ThreadPoolExecutor(max_workers=args.clients) as executor:
            futures = {}
            for job in jobs:
                delay = t0 + job.offset_s - time.monotonic()
                if delay > 0 and STOP_EVENT.wait(delay):
                    break
                if STOP_EVENT.is_set():
                    break
                futures[executor.submit(send_one, job, args)] = job
                submitted += 1

            # Ghi ngay khi tung phien ket thuc.
            for future in as_completed(futures):
                write(future.result(), futures[future])
    finally:
        csv_logger.close()

    elapsed = time.monotonic() - t0
    print("\n========== SMTP RESULT ==========")
    print("Planned:", len(jobs), "| Submitted:", submitted,
          "| Stopped early:", STOP_EVENT.is_set())
    for k, v in counts.items():
        print("{}: {}".format(k, v))
    print("Elapsed: {:.2f} s | Throughput: {:.2f} mail/s".format(
        elapsed, submitted / elapsed if elapsed > 0 else 0))
    print("CSV:", args.output)


def main():
    config = load_config()
    lg = config["load_generator"]

    p = argparse.ArgumentParser(description="PACT-LB SMTP mail load generator")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--send", action="store_true", help="Gui thu that toi VIP")
    mode.add_argument("--dry-run", action="store_true", help="Chi sinh va in ke hoach")

    p.add_argument("--duration", type=float, default=None,
                   help="Thoi luong gui (s). Neu bo trong: dung --count")
    p.add_argument("--count", type=int, default=None,
                   help="So thu (chi dung khi khong co --duration)")
    p.add_argument("--rate", type=float, default=None, help="Thu/giay (mac dinh config)")
    p.add_argument("--rate-profile", default=None,
                   help='Doi toc do theo thoi gian, vd "0:5,30:25,60:5"')
    p.add_argument("--burst", type=int, default=None)
    p.add_argument("--clients", type=int, default=None)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--attachment-pct", type=float, default=None,
                   help="%% thu dinh kem (mac dinh theo config, vd 20)")
    p.add_argument("--flood-window", nargs=2, type=float, action="append",
                   metavar=("START", "END"), default=None,
                   help="Cua so flood (s tu luc bat dau tai); lap lai duoc")

    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--timeout", type=float, default=None)
    p.add_argument("--sender", default="pact-lb@localhost")
    p.add_argument("--recipient", default="pact-lb@localhost")

    p.add_argument("--algo", default="PACT")
    p.add_argument("--scenario", default="basic_flood_test")
    p.add_argument("--run-id", default=None)
    p.add_argument("--output", default=None, help="File CSV ket qua")
    p.add_argument("--verbose", action="store_true")

    args = p.parse_args()

    args.rate = args.rate or lg["rate_per_second"]
    args.burst = lg["burst_size"] if args.burst is None else args.burst
    args.clients = args.clients or lg["clients"]
    args.seed = lg["random_seed"] if args.seed is None else args.seed
    args.attachment_pct = (lg["message"]["attachment"]["percentage"]
                           if args.attachment_pct is None else args.attachment_pct)
    args.host = args.host or config["network"]["vip"]
    args.port = args.port or config["network"]["smtp_port"]
    args.timeout = args.timeout or lg.get("timeout_seconds", 10.0)
    args.run_id = args.run_id or datetime.now().strftime("run_%Y%m%d_%H%M%S")
    args.output = Path(args.output or PROJECT_ROOT / config["logging"]["results_file"])

    if args.clients <= 0 or args.burst < 0 or args.timeout <= 0:
        p.error("clients/burst/timeout khong hop le")
    if not 0 <= args.attachment_pct <= 100:
        p.error("--attachment-pct phai trong 0..100")

    profile = parse_rate_profile(args.rate_profile, args.rate)

    if args.duration is not None:
        if args.duration <= 0:
            p.error("--duration phai > 0")
        offsets = build_schedule(profile, args.duration, args.burst)
    else:
        count = args.count or lg["total_requests"]
        rate = profile[0][1]
        offsets = [0.0] * min(args.burst, count)
        while len(offsets) < count:
            offsets.append(round((len(offsets) - min(args.burst, count) + 1) / rate, 6))

    windows = sorted(tuple(w) for w in (args.flood_window or []))
    jobs = generate_jobs(config, offsets, args.seed, args.attachment_pct)

    small = sum(j.mail_type == "small" for j in jobs)
    print("========== PACT-LB MAIL GENERATOR ==========")
    print("Total emails:", len(jobs), "| small:", small, "| attachment:", len(jobs) - small)
    print("Seed:", args.seed, "| Rate profile:", profile)
    print("Plan hash:", plan_hash(jobs))
    for job in jobs[:5]:
        print("  ID={} t={:.2f}s type={} size={}".format(
            job.request_id, job.offset_s, job.mail_type, job.msg_size_bytes))

    if args.send:
        install_signal_handlers()
        run_sender(jobs, args, windows)
    else:
        print("\nDRY RUN: no email was sent.")


if __name__ == "__main__":
    main()
