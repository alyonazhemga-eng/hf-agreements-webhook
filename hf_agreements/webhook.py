"""Приём событий Хантфлоу и очередь запросов согласия по email."""

import hashlib
import hmac
import json
import logging
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from .api.sync_client import HFClient

MAX_BODY = 2 * 1024 * 1024
LOG = logging.getLogger("huntflow-consent")


@contextmanager
def database(path):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        yield db


def init_db(path):
    with database(path) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                account INTEGER, log_id INTEGER, applicant INTEGER,
                vacancy INTEGER, stage INTEGER, eligible INTEGER,
                state TEXT DEFAULT 'queued', detail TEXT, attempts INTEGER DEFAULT 0,
                due INTEGER DEFAULT 0, job_id TEXT,
                PRIMARY KEY (account, log_id)
            )
        """)
        # GET is safe to retry. POST may have reached Huntflow before shutdown.
        db.execute("CREATE INDEX IF NOT EXISTS jobs_pending ON jobs (account, state, due)")
        db.execute("CREATE INDEX IF NOT EXISTS jobs_applicant ON jobs (account, applicant, state)")
        db.execute("UPDATE jobs SET state='queued' WHERE state='checking'")
        db.execute("UPDATE jobs SET state='review', detail='interrupted_post' "
                   "WHERE state='sending'")


def positive(value):
    return type(value) is int and value > 0


def matching_event(body, account, stages, pilot_vacancy, pilot_applicant, live):
    payload = json.loads(body)
    if not isinstance(payload, dict):
        return None
    meta = payload.get("meta") or {}
    if (
        meta.get("event_type") != "APPLICANT"
        or meta.get("webhook_action") != "ADD"
        or (meta.get("account") or {}).get("id") != account
    ):
        return None
    event = payload.get("event") or {}
    log = event.get("applicant_log") or {}
    stage = (log.get("status") or {}).get("id")
    if log.get("type") != "STATUS" or not positive(stage) or stage not in stages:
        return None
    applicant = (event.get("applicant") or {}).get("id")
    vacancy = (log.get("vacancy") or {}).get("id")
    log_id = log.get("id")
    if not all(map(positive, (applicant, vacancy, log_id))):
        raise ValueError("Missing event ID fields")
    if pilot_vacancy is not None and vacancy != pilot_vacancy:
        return None
    if pilot_applicant is not None and applicant != pilot_applicant:
        return None
    return account, log_id, applicant, vacancy, stage, int(live)


def receiver(path, secret, account, stages, pilot_vacancy, pilot_applicant, live):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, format, *args):
            pass

        def respond(self, status):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self.respond(204 if self.path == "/healthz" else 404)

        def do_POST(self):
            if self.path != "/huntflow/webhook":
                self.respond(404)
                return
            event_type = self.headers.get("X-Huntflow-Event")
            if event_type == "PING":
                self.respond(204)
                return
            try:
                size = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                size = -1
            if not 0 <= size <= MAX_BODY or self.headers.get("Transfer-Encoding"):
                self.respond(413)
                return

            try:
                body = self.rfile.read(size)
            except TimeoutError:
                self.respond(408)
                return
            if len(body) != size:
                self.respond(400)
                return
            expected = hmac.new(secret, body, hashlib.sha256).hexdigest().encode()
            signature = self.headers.get("X-Huntflow-Signature", "").encode()
            if not hmac.compare_digest(expected, signature):
                self.respond(401)
                return
            if event_type != "APPLICANT":
                self.respond(204)
                return

            try:
                job = matching_event(body, account, stages, pilot_vacancy, pilot_applicant, live)
            except (ValueError, AttributeError):
                LOG.warning("invalid_signed_event")
                self.respond(400)
                return
            if job:
                try:
                    with database(path) as db:
                        db.execute(
                            "INSERT OR IGNORE INTO jobs "
                            "(account,log_id,applicant,vacancy,stage,eligible) VALUES (?,?,?,?,?,?)",
                            job,
                        )
                except sqlite3.Error:
                    LOG.error("could_not_persist_event")
                    self.respond(503)
                    return
            self.respond(204)

    return Handler


def finish(path, account, log_id, state, detail=None, job_id=None, delay=0):
    with database(path) as db:
        db.execute(
            "UPDATE jobs SET state=?, detail=?, job_id=?, due=? WHERE account=? AND log_id=?",
            (state, detail, job_id, int(time.time()) + delay, account, log_id),
        )
    LOG.info("log_id=%s state=%s detail=%s job_id=%s", log_id, state, detail, job_id)


def check_applicant(data, vacancy, stage):
    if not isinstance(data, dict) or not isinstance(data.get("links"), list):
        raise ValueError("Unexpected applicant schema")
    if not any(link.get("vacancy") == vacancy and link.get("status") == stage
               for link in data["links"]):
        return "stage_changed"
    if not data.get("email"):
        return "no_email"
    agreement = data.get("agreement")
    if agreement is not None and agreement.get("state") != "not_sent":
        state = agreement.get("state")
        if state in {"sent", "accepted", "declined", "send_error"}:
            return "agreement_" + state
        return "agreement_unknown"
    return None


def process_one(path, client, active_account, stages, pilot_vacancy, pilot_applicant, live):
    with database(path) as db:
        row = db.execute(
            "SELECT account,log_id,applicant,vacancy,stage,eligible,attempts "
            "FROM jobs WHERE account=? AND state='queued' AND due<=? ORDER BY rowid LIMIT 1",
            (active_account, int(time.time())),
        ).fetchone()
        if row is None:
            return False
        account, log_id, applicant, vacancy, stage, eligible, attempts = row
        db.execute("UPDATE jobs SET state='checking', attempts=attempts+1 "
                   "WHERE account=? AND log_id=?", (account, log_id))
        previous = db.execute(
            "SELECT 1 FROM jobs WHERE account=? AND applicant=? "
            "AND state IN ('submitted','sending','review') LIMIT 1", (account, applicant)
        ).fetchone()

    if (
        stage not in stages
        or (pilot_vacancy is not None and vacancy != pilot_vacancy)
        or (pilot_applicant is not None and applicant != pilot_applicant)
    ):
        finish(path, account, log_id, "skipped", "outside_current_filters")
        return True
    try:
        reason = check_applicant(client.get_applicant(account, applicant), vacancy, stage)
    except httpx.HTTPStatusError as error:
        code = error.response.status_code
        retry = (code == 429 or code >= 500) and attempts < 4
        finish(path, account, log_id, "queued" if retry else "failed",
               f"get_http_{code}", delay=5 * (2 ** attempts) if retry else 0)
        return True
    except (httpx.RequestError, ValueError, AttributeError):
        retry = attempts < 4
        finish(path, account, log_id, "queued" if retry else "failed",
               "get_failed", delay=5 * (2 ** attempts) if retry else 0)
        return True

    if not (eligible and live):
        finish(path, account, log_id, "dry_run", reason)
    elif reason or previous:
        finish(path, account, log_id, "skipped", reason or "prior_submission_or_review")
    else:
        finish(path, account, log_id, "sending")
        try:
            result = client.request_agreement_email(account, applicant)
            job_id = result.get("job_id")
            if not isinstance(job_id, str) or not job_id or not result.get("sent_to"):
                raise ValueError("Missing submission fields")
        except httpx.HTTPStatusError as error:
            state = "rejected" if error.response.status_code in {400, 401, 402, 403, 404, 422} else "review"
            finish(path, account, log_id, state, api_error_detail(error.response))
        except (httpx.RequestError, ValueError, AttributeError):
            finish(path, account, log_id, "review", "post_result_unknown")
        else:
            finish(path, account, log_id, "submitted", job_id=job_id)
    return True


def api_error_detail(response):
    parts = [f"http_{response.status_code}"]
    request_id = response.headers.get("X-Request-ID", "")
    if re.fullmatch(r"[a-fA-F0-9-]{16,64}", request_id):
        parts.append(f"request_id={request_id}")
    try:
        payload = response.json()
    except ValueError:
        return " ".join(parts)
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if isinstance(errors, list):
        for item in errors[:3]:
            code = item.get("type") if isinstance(item, dict) else None
            if isinstance(code, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}", code):
                parts.append(f"type={code}")
    return " ".join(parts)


def serve(token, account, stages, secret, path, port, pilot_vacancy, pilot_applicant, live):
    client = HFClient(token, timeout=10)
    handler = receiver(path, secret.encode(), account, stages, pilot_vacancy, pilot_applicant, live)

    with ThreadingHTTPServer(("0.0.0.0", port), handler) as server:
        init_db(path)

        def work():
            while True:
                try:
                    if not process_one(path, client, account, stages, pilot_vacancy, pilot_applicant, live):
                        time.sleep(1)
                except Exception as error:
                    LOG.error("worker_stopped error=%s", type(error).__name__)
                    server.shutdown()
                    return

        threading.Thread(target=work, daemon=True).start()
        LOG.info("started email_enabled=%s vacancy=%s applicant=%s", live, pilot_vacancy, pilot_applicant)
        server.serve_forever()
