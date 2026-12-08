import asyncio, time
from aiosmtpd.controller import Controller

MAX_SESSIONS = 10
BASE_DELAY = 0.05
SIZE_FACTOR = 0.00002  # giây/byte

active_sessions = 0

class MailHandler:
    async def handle_MAIL(self, server, session, envelope, address, mail_options):
        global active_sessions
        if active_sessions >= MAX_SESSIONS:
            return '421 Too many concurrent sessions, try again later'
        active_sessions += 1
        envelope.mail_from = address
        return '250 OK'

    async def handle_DATA(self, server, session, envelope):
        global active_sessions
        try:
            size = len(envelope.content)
            delay = BASE_DELAY + SIZE_FACTOR * size
            await asyncio.sleep(delay)
            log_event(size=size, status='delivered')
            return '250 Message accepted for delivery'
        finally:
            active_sessions -= 1

if __name__ == '__main__':
    controller = Controller(MailHandler(), hostname='0.0.0.0', port=8025)
    controller.start()
    input('Server running, press Enter to stop\n')
    controller.stop()
