#!/usr/bin/env python3

import asyncio
import csv
import os
import signal
import threading
from datetime import datetime, timezone

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP


HOST = os.getenv("SMTP_HOST", "0.0.0.0")
PORT = int(os.getenv("SMTP_PORT", "25"))

# So phien SMTP (ket noi TCP) dong thoi toi da tren moi backend.
MAX_SESSIONS = int(os.getenv("SMTP_MAX_SESSIONS", "10"))

# Phien ranh qua lau se bi dong de giai phong slot (giay).
SESSION_TIMEOUT = float(os.getenv("SMTP_SESSION_TIMEOUT", "30"))

SERVER_ID = os.getenv("SERVER_ID", "unknown")
LOG_FILE = os.getenv(
    "SMTP_LOG_FILE",
    f"/tmp/smtp-{SERVER_ID}.csv"
)

# Thoi gian xu ly = nen + he so x kich thuoc (viec 2.1, mo phong quet thu).
# Truoc day 0.00002 s/byte: thu 0,5 MB mat 10 s, 5 MB mat 100 s -> vuot timeout
# 10 s cua client, KHONG thu lon nao gui xong (M2/M7 khong hop le, do 12/12).
# 1e-6 s/byte: 20 KB ~ 0,07 s; 0,5 MB ~ 0,55 s; 5 MB ~ 5 s (lon hon ro, van < 10 s).
BASE_DELAY = float(os.getenv("SMTP_BASE_DELAY", "0.05"))
SIZE_FACTOR = float(os.getenv("SMTP_SIZE_FACTOR", "0.000001"))

_log_lock = threading.Lock()


class SessionCounter:
    """
    Dem so phien SMTP dang mo, an toan voi thread.

    Slot duoc lay khi client ket noi va tra lai khi ket noi dong
    (connection_lost), nen bo dem luon dung ke ca khi client ngat
    ket noi truoc DATA, gui RSET/QUIT, hay bi timeout.
    """

    def __init__(self, limit):
        self.limit = limit
        self._active = 0
        self._lock = threading.Lock()

    def try_acquire(self):
        with self._lock:
            if self._active >= self.limit:
                return False
            self._active += 1
            return True

    def release(self):
        with self._lock:
            if self._active > 0:
                self._active -= 1

    @property
    def active(self):
        with self._lock:
            return self._active


SESSIONS = SessionCounter(MAX_SESSIONS)


def log_event(size, status):
    """Append one SMTP transaction to the CSV log."""
    with _log_lock:
        new_file = not os.path.exists(LOG_FILE)

        with open(LOG_FILE, "a", newline="") as f:
            writer = csv.writer(f)

            if new_file:
                writer.writerow([
                    "timestamp",
                    "server_id",
                    "message_size",
                    "status"
                ])

            writer.writerow([
                datetime.now(timezone.utc).isoformat(),
                SERVER_ID,
                size,
                status
            ])


class LimitedSMTP(SMTP):
    """SMTP server gan vong doi phien voi vong doi ket noi TCP."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.has_session_slot = False
        self._slot_checked = False

    def connection_made(self, transport):
        super().connection_made(transport)

        # connection_made duoc goi lai sau STARTTLS: chi lay slot 1 lan.
        if not self._slot_checked:
            self._slot_checked = True
            self.has_session_slot = SESSIONS.try_acquire()

    def eof_received(self):
        # Client dong ket noi (ke ca truoc DATA): tra False de transport
        # dong ngay, connection_lost chay va tra slot, khong giu socket
        # half-open toi khi het timeout.
        super().eof_received()
        return False

    def connection_lost(self, error):
        try:
            super().connection_lost(error)
        finally:
            if self.has_session_slot:
                self.has_session_slot = False
                SESSIONS.release()


class LimitedController(Controller):
    def factory(self):
        return LimitedSMTP(self.handler, **self.SMTP_kwargs)


class MailHandler:

    async def handle_MAIL(self, server, session, envelope, address,
                          mail_options):
        if not getattr(server, "has_session_slot", True):
            log_event(size=0, status="rejected_busy")
            # Dong ket noi sau khi phan hoi 421 da duoc ghi ra.
            if server.transport is not None:
                server.loop.call_soon(server.transport.close)
            return "421 Too many concurrent sessions, try again later"

        envelope.mail_from = address
        envelope.mail_options.extend(mail_options)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        size = len(envelope.original_content or b"")

        delay = BASE_DELAY + SIZE_FACTOR * size
        await asyncio.sleep(delay)

        log_event(size=size, status="accepted")

        print(
            f"[SMTP] server={SERVER_ID} "
            f"from={envelope.mail_from} "
            f"to={envelope.rcpt_tos} "
            f"size={size} "
            f"delay={delay:.4f}s "
            f"active_sessions={SESSIONS.active}",
            flush=True
        )

        return "250 Message accepted for delivery"


def main():
    controller = LimitedController(
        MailHandler(),
        hostname=HOST,
        # Banner "220 <host> PACT-LB h3": load generator doc server_id tu day.
        ident=f"PACT-LB {SERVER_ID}",
        port=PORT,
        server_kwargs={"timeout": SESSION_TIMEOUT}
    )

    stop_event = threading.Event()

    def request_stop(signum, frame):
        print(f"[SMTP] Received signal {signum}", flush=True)
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    print(
        f"[SMTP] Starting {SERVER_ID} on {HOST}:{PORT} "
        f"(max_sessions={MAX_SESSIONS})",
        flush=True
    )

    controller.start()
    print("[SMTP] Server ready", flush=True)

    try:
        stop_event.wait()
    finally:
        print("[SMTP] Stopping server...", flush=True)
        controller.stop()
        print("[SMTP] Server stopped", flush=True)


if __name__ == "__main__":
    main()
