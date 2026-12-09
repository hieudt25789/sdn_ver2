
import argparse
import hashlib
import random
import smtplib
import socket
import string
import sys
import time

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import yaml


# Project paths
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Import project CSV logger
sys.path.insert(0, str(PROJECT_ROOT / "logging"))
from csv_logger import CSVLogger


@dataclass
class MailJob:
    request_id: int
    mail_type: str
    msg_size_bytes: int
    payload: bytes
    payload_hash: str


def load_config():
    config_path = PROJECT_ROOT / "config" / "config.yaml"

    with open(config_path, "r", encoding="utf-8") as file:
        return yaml.safe_load(file)


def generate_jobs(config, count, seed):
    settings = config["load_generator"]
    message_config = settings["message"]

    rng = random.Random(seed)

    small_count = round(
        count * message_config["small"]["percentage"] / 100
    )
    attachment_count = count - small_count

    mail_types = (
        ["small"] * small_count
        + ["attachment"] * attachment_count
    )

    rng.shuffle(mail_types)

    jobs = []

    for request_id, mail_type in enumerate(mail_types, start=1):
        size_config = message_config[mail_type]

        size = rng.randint(
            size_config["min_size_bytes"],
            size_config["max_size_bytes"]
        )

        if mail_type == "small":
            alphabet = string.ascii_letters + string.digits + " "
            payload = "".join(
                rng.choice(alphabet) for _ in range(size)
            ).encode("ascii")
        else:
            payload = bytes(
                rng.getrandbits(8) for _ in range(size)
            )

        payload_hash = hashlib.sha256(payload).hexdigest()

        jobs.append(
            MailJob(
                request_id=request_id,
                mail_type=mail_type,
                msg_size_bytes=size,
                payload=payload,
                payload_hash=payload_hash
            )
        )

    return jobs


def build_email(job, sender, recipient):
    msg = EmailMessage()

    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = "PACT-LB test mail {}".format(job.request_id)

    msg["X-Request-ID"] = str(job.request_id)
    msg["X-Mail-Type"] = job.mail_type
    msg["X-Payload-SHA256"] = job.payload_hash

    if job.mail_type == "small":
        msg.set_content(job.payload.decode("ascii"))
    else:
        msg.set_content(
            "PACT-LB test email with attachment. Request ID: {}".format(
                job.request_id
            )
        )

        msg.add_attachment(
            job.payload,
            maintype="application",
            subtype="octet-stream",
            filename="attachment_{}.bin".format(job.request_id)
        )

    return msg

def parse_server_id(banner):
    # Banner SMTP: "220 <hostname> PACT-LB <server_id>"
    # Tra ve server_id cua backend thuc su da phuc vu ket noi nay.
    if isinstance(banner, bytes):
        banner = banner.decode("utf-8", "replace")

    if "PACT-LB" in banner:
        tail = banner.split("PACT-LB", 1)[1].split()
        if tail:
            return tail[0]

    return "unknown"

def send_one(job, host, port, timeout, sender, recipient):
    start_time = time.monotonic()
    server_id = "unknown"

    try:
        msg = build_email(job, sender, recipient)

        smtp = smtplib.SMTP(timeout=timeout)
        try:
            # Doc banner de biet backend thuc su (LB da chuyen tiep toi dau)
            _, banner = smtp.connect(host, port)
            server_id = parse_server_id(banner)
            refused = smtp.send_message(msg)
        finally:
            try:
                smtp.quit()
            except smtplib.SMTPException:
                pass

        elapsed_ms = (time.monotonic() - start_time) * 1000
        status = "rejected" if refused else "delivered"

        return {
            "request_id": job.request_id,
            "status": status,
            "smtp_stage": "send_message",
            "msg_size_bytes": job.msg_size_bytes,
            "rt_ms": elapsed_ms,
            "server_id": server_id,
            "error": ""
        }

    except (socket.timeout, TimeoutError):
        status = "timeout"
        error = "SMTP timeout"

    except smtplib.SMTPRecipientsRefused as exc:
        status = "rejected"
        error = str(exc)

    except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected):
        status = "refused"
        error = "SMTP connection refused or disconnected"

    except OSError as exc:
        status = "refused"
        error = str(exc)

    except smtplib.SMTPException as exc:
        status = "rejected"
        error = str(exc)

    elapsed_ms = (time.monotonic() - start_time) * 1000

    return {
        "request_id": job.request_id,
        "status": status,
        "smtp_stage": "connect_or_send",
        "msg_size_bytes": job.msg_size_bytes,
        "rt_ms": elapsed_ms,
        "server_id": server_id,
        "error": error
    }

def run_sender(jobs, args, config):
    results = []
    futures = []

    print("\nConnecting target: {}:{}".format(args.host, args.port))
    print("Clients: {}".format(args.clients))
    print("Rate: {} emails/second".format(args.rate))
    print("Burst: {}".format(args.burst))
    print("Algorithm: {}".format(args.algo))
    print("Scenario: {}".format(args.scenario))
    print("Run ID: {}".format(args.run_id))
    print("Phase: {}".format(args.phase))
    print("Starting SMTP load...\n")

    # Read CSV output path
    results_file = config.get("logging", {}).get(
        "results_file",
        "results/results.csv"
    )

    csv_logger = CSVLogger(PROJECT_ROOT / results_file)

    start_time = time.monotonic()

    try:
        # Send emails using multiple worker threads
        with ThreadPoolExecutor(max_workers=args.clients) as executor:
            next_release = time.monotonic()

            for index, job in enumerate(jobs):

                # First burst messages are released immediately
                if index >= args.burst:
                    next_release += 1.0 / args.rate
                    delay = next_release - time.monotonic()

                    if delay > 0:
                        time.sleep(delay)

                future = executor.submit(
                    send_one,
                    job,
                    args.host,
                    args.port,
                    args.timeout,
                    args.sender,
                    args.recipient
                )

                futures.append(future)

            # Ghi ket qua NGAY khi tung request hoan thanh, khong cho tat ca xong.
            # Nho vay neu run bi ngat giua chung, du lieu da chay van con trong CSV.
            for future in as_completed(futures):
                result = future.result()
                results.append(result)

                csv_logger.log({
                    "algo": args.algo,
                    "scenario": args.scenario,
                    "run_id": args.run_id,
                    "request_id": result["request_id"],
                    "server_id": result["server_id"],
                    "status": result["status"],
                    "rt_ms": round(result["rt_ms"], 3),
                    "smtp_stage": result["smtp_stage"],
                    "msg_size_bytes": result["msg_size_bytes"],
                    "phase": args.phase
                })
    finally:
        csv_logger.close()

    elapsed = time.monotonic() - start_time

    delivered = sum(r["status"] == "delivered" for r in results)
    rejected = sum(r["status"] == "rejected" for r in results)
    refused = sum(r["status"] == "refused" for r in results)
    timeout = sum(r["status"] == "timeout" for r in results)

    print("\n========== SMTP RESULT ==========")
    print("Total emails:", len(results))
    print("Accepted by SMTP:", delivered)
    print("Rejected:", rejected)
    print("Refused:", refused)
    print("Timeout:", timeout)
    print("Elapsed time: {:.2f} seconds".format(elapsed))

    if elapsed > 0:
        print(
            "Actual throughput: {:.2f} emails/second".format(
                len(results) / elapsed
            )
        )

    for result in results:
        print(
            "ID={:<4} status={:<9} size={:<9} rt={:.2f} ms".format(
                result["request_id"],
                result["status"],
                result["msg_size_bytes"],
                result["rt_ms"]
            )
        )

        if result["error"]:
            print("  Error:", result["error"])

    print("\nCSV results saved to:", PROJECT_ROOT / results_file)
    print("SMTP load generator finished. Workers cleaned up.")

    return results


def main():
    config = load_config()
    settings = config["load_generator"]

    parser = argparse.ArgumentParser(
        description="PACT-LB SMTP mail load generator"
    )

    mode = parser.add_mutually_exclusive_group()

    mode.add_argument(
        "--send",
        action="store_true",
        help="Send emails to the configured SMTP VIP"
    )

    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate and verify emails without sending"
    )

    parser.add_argument("--count", type=int, default=None)
    parser.add_argument("--clients", type=int, default=None)
    parser.add_argument("--rate", type=float, default=None)
    parser.add_argument("--burst", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)

    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--timeout", type=float, default=5.0)

    parser.add_argument(
        "--sender",
        default="pact-lb@localhost"
    )

    parser.add_argument(
        "--recipient",
        default="pact-lb@localhost"
    )

    # Experiment metadata
    parser.add_argument(
        "--algo",
        default=config.get("experiment", {}).get(
            "algorithms", ["PACT"]
        )[0]
    )

    parser.add_argument(
        "--scenario",
        default="basic_flood_test"
    )

    parser.add_argument(
        "--run-id",
        default=None
    )

    parser.add_argument(
        "--phase",
        choices=["before", "during", "after"],
        default="before"
    )

    args = parser.parse_args()

    # Apply configuration defaults
    args.count = (
        settings["total_requests"]
        if args.count is None else args.count
    )

    args.clients = (
        settings["clients"]
        if args.clients is None else args.clients
    )

    args.rate = (
        settings["rate_per_second"]
        if args.rate is None else args.rate
    )

    args.burst = (
        settings["burst_size"]
        if args.burst is None else args.burst
    )

    args.seed = (
        settings["random_seed"]
        if args.seed is None else args.seed
    )

    args.host = args.host or config["network"]["vip"]
    args.port = args.port or config["network"]["smtp_port"]

    if args.run_id is None:
        args.run_id = datetime.now().strftime("run_%Y%m%d_%H%M%S")

    # Validate arguments
    if args.count <= 0:
        parser.error("--count must be greater than zero")

    if args.clients <= 0:
        parser.error("--clients must be greater than zero")

    if args.rate <= 0:
        parser.error("--rate must be greater than zero")

    if args.burst <= 0:
        parser.error("--burst must be greater than zero")

    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")

    # Generate deterministic jobs
    jobs = generate_jobs(config, args.count, args.seed)

    small = [job for job in jobs if job.mail_type == "small"]

    attachment = [
        job for job in jobs if job.mail_type == "attachment"
    ]

    print("========== PACT-LB MAIL GENERATOR ==========")
    print("Target VIP: {}:{}".format(args.host, args.port))
    print("Total emails:", len(jobs))
    print("Random seed:", args.seed)
    print("Small emails:", len(small))
    print("Attachment emails:", len(attachment))

    print("\nFirst 10 generated jobs:")

    for job in jobs[:10]:
        print(
            "ID={}, type={}, size={} bytes, hash={}".format(
                job.request_id,
                job.mail_type,
                job.msg_size_bytes,
                job.payload_hash[:16]
            )
        )

    if args.send:
        run_sender(jobs, args, config)

    else:
        print("\nDRY RUN: no email was sent.")
        print("Generation completed successfully.")


if __name__ == "__main__":
    main()
