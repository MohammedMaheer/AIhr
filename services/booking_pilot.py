"""Opt-in shortlisted applicant booking; one calendar, fixed hourly grid."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import secrets
from zoneinfo import ZoneInfo

import requests
from fastapi import HTTPException
from psycopg2 import IntegrityError

from services import calendar_service
from services.email_service import _send_via_graph

UTC = timezone.utc
BUFFER = timedelta(minutes=15)
LENGTH = timedelta(minutes=30)


def _digest(token):
    if not isinstance(token, str) or len(token) != 43:
        raise HTTPException(404, "Invalid interview link.")
    return sha256(token.encode()).hexdigest()


def _account(db, owner, expected=None):
    def identity():
        saved = db.get_oauth_token(owner, "microsoft") or {}
        return (saved.get("extra") or {}).get("account_id")

    account = identity()
    if not account or (expected and account != expected):
        raise HTTPException(409, "The organizer needs to reconnect the original Outlook account.")
    token, actor = calendar_service._get_valid_token("microsoft", owner, db, delegated_actor=True)
    if not token or actor != "me" or identity() != account:
        raise HTTPException(409, "Outlook access is unavailable.")
    return account, token


def _utc(value):
    if value["timeZone"] != "UTC":
        raise ValueError("Unexpected calendar timezone")
    return datetime.fromisoformat(value["dateTime"]).replace(tzinfo=UTC)


def free_slots(token, zone, now):
    tz = ZoneInfo(zone)
    tomorrow = now.astimezone(tz).date() + timedelta(days=1)
    start = datetime.combine(tomorrow, datetime.min.time(), tz)
    try:
        response = requests.get("https://graph.microsoft.com/v1.0/me/calendarView",
            headers={"Authorization": "Bearer " + token, "Prefer": 'outlook.timezone="UTC"'},
            params={"startDateTime": start.isoformat(), "endDateTime": (start+timedelta(days=7)).isoformat(),
                    "$select": "start,end,isCancelled,showAs", "$top": 500},
            allow_redirects=False, timeout=10)
        response.raise_for_status()
        events = response.json()
        if events.get("@odata.nextLink") or not isinstance(events["value"], list):
            raise ValueError("Incomplete calendar")
        busy = [(_utc(e["start"]), _utc(e["end"])) for e in events["value"]
                if not e.get("isCancelled") and e.get("showAs") != "free"]
        if any(end <= begin for begin, end in busy):
            raise ValueError("Invalid calendar range")
    except (ValueError, KeyError, TypeError, AttributeError, requests.RequestException):
        raise HTTPException(503, "Calendar availability cannot be verified. Please try again later.") from None
    weekend = {4, 5} if zone == "Asia/Riyadh" else {5, 6}
    slots = []
    for days in range(7):
        for hour in range(9, 17):
            slot = start + timedelta(days=days, hours=hour)
            if slot.weekday() in weekend or slot < now + timedelta(hours=12):
                continue
            if not any(slot - BUFFER < end and slot + LENGTH + BUFFER > begin for begin, end in busy):
                slots.append(slot.astimezone(UTC))
    return slots


def issue(db, application_id, company, owner, zone):
    if zone not in ("Asia/Dubai", "Asia/Riyadh"):
        raise HTTPException(422, "Choose Dubai or Riyadh time.")
    user = db.get_hr_task_user(owner, company)
    if not user or user["user_type"] not in ("tenant_admin", "super_admin"):
        raise HTTPException(403, "An active workspace administrator is required.")
    account, _ = _account(db, owner)
    token = secrets.token_urlsafe(32)
    with db.get_cursor() as (cur, _):
        cur.execute("""INSERT INTO interview_booking_links
            (application_id,application_version,company_id,organizer_id,account_id,zone,token_digest,expires_at)
            SELECT a.id,a.version,a.company_id,%s,%s,%s,%s,now()+interval '48 hours'
            FROM job_applications a WHERE a.id=%s AND a.company_id=%s AND a.status='shortlisted'
            AND EXISTS (SELECT 1 FROM tenant_companies c WHERE c.id=a.company_id AND c.is_active IS TRUE)
            AND NOT EXISTS (SELECT 1 FROM scheduled_interviews s
                WHERE s.job_application_id=a.id AND s.status='scheduled')
            ON CONFLICT (application_id) DO UPDATE SET
                application_version=EXCLUDED.application_version,
                organizer_id=EXCLUDED.organizer_id,account_id=EXCLUDED.account_id,
                zone=EXCLUDED.zone,token_digest=EXCLUDED.token_digest,expires_at=EXCLUDED.expires_at,
                interview_id=NULL,code_digest=NULL,code_sent_at=NULL,attempts=0,code_count=0
            WHERE interview_booking_links.slot IS NULL RETURNING application_id""",
            (owner, account, zone, _digest(token), application_id, company))
        if not cur.fetchone():
            raise HTTPException(409, "Only shortlisted applicants without a booking can receive a link.")
    return "/interview-booking#" + token


def _busy(cur, account, owner):
    cur.execute("""SELECT (interview_date+interview_time) AT TIME ZONE COALESCE(NULLIF(time_zone,''),'UTC') AS begins,
        duration_minutes FROM scheduled_interviews WHERE status='scheduled'
        AND (calendar_account_id=%s OR created_by::text=%s)
        AND interview_date BETWEEN current_date-1 AND current_date+9""", (account, str(owner)))
    return [(r["begins"], r["begins"]+timedelta(minutes=r["duration_minutes"] or 60))
            for r in cur.fetchall() if r["begins"]]


def _overlaps(slot, busy):
    return any(slot - BUFFER < end and slot + LENGTH + BUFFER > begin for begin, end in busy)


def _new_code():
    return f"{secrets.randbelow(1000000):06d}"


def _code_digest(token, code):
    # The high-entropy link secret is not stored alongside the code digest.
    return sha256(f"{token}:{code}".encode()).hexdigest()


def _send_code(db, row, token):
    code = _new_code()
    with db.get_cursor() as (cur, _):
        cur.execute("""UPDATE interview_booking_links SET code_digest=%s,code_sent_at=now(),
                   attempts=0,code_count=code_count+1 WHERE token_digest=%s
                   AND slot IS NULL AND interview_id IS NULL AND expires_at>now()
                   AND code_count<5 AND (code_sent_at IS NULL OR code_sent_at<=now()-interval '1 minute')
                   RETURNING application_id""", (_code_digest(token, code), row["token_digest"]))
        if not cur.fetchone():
            raise HTTPException(429, "Please wait before requesting another code.")
    _, access = _account(db, row["organizer_id"], row["account_id"])
    body = f"""<h2>Efforts Solutions</h2>
        <p>Your interview booking code is valid for 10 minutes. Do not share this code.</p>
        <p style="font-size:26px"><strong>{code}</strong></p>
        <p lang="ar" dir="rtl">رمز حجز المقابلة صالح لمدة ١٠ دقائق. لا تشارك الرمز مع أحد.</p>"""
    result = _send_via_graph(access, "me", row["normalized_email"], "Interview booking code | رمز حجز المقابلة", body)
    if not result.get("success"):
        raise HTTPException(503, "Unable to send a booking code.")
    return {"sent": True}


def _verify_code(db, digest, token, code):
    invalid = HTTPException(403, "Invalid or expired verification code.")
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
        raise invalid
    proof = _code_digest(token, code)
    with db.get_cursor() as (cur, _):
        cur.execute("""UPDATE interview_booking_links
            SET attempts=attempts+CASE WHEN code_digest=%s THEN 0 ELSE 1 END
            WHERE token_digest=%s AND slot IS NULL AND interview_id IS NULL AND expires_at>now()
            AND code_sent_at>now()-interval '10 minutes' AND attempts<5
            RETURNING code_digest=%s AS accepted""", (proof, digest, proof))
        result = cur.fetchone()
    # Commit failed attempts even when denying access.
    if not result or not result["accepted"]:
        raise invalid
    return proof


def availability(db, token, selected=None, *, code=None, send_code=False):
    digest = _digest(token)
    with db.get_cursor() as (cur, _):
        cur.execute("""SELECT b.*, a.candidate_name,a.normalized_email,p.title
            FROM interview_booking_links b
            JOIN job_applications a ON a.id=b.application_id AND a.company_id=b.company_id
            JOIN job_application_pages p ON p.id=a.page_id AND p.company_id=b.company_id
            JOIN tenant_companies c ON c.id=b.company_id
            WHERE b.token_digest=%s AND b.expires_at>now() AND b.slot IS NULL AND b.interview_id IS NULL
            AND c.is_active IS TRUE AND a.status='shortlisted' AND a.version=b.application_version
            AND NOT EXISTS(SELECT 1 FROM scheduled_interviews s
                WHERE s.job_application_id=a.id AND s.status='scheduled')""", (digest,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(410, "This link has expired or is no longer available.")
    owner, company = row["organizer_id"], row["company_id"]
    user = db.get_hr_task_user(owner, company)
    if not user or user["user_type"] not in ("tenant_admin", "super_admin"):
        raise HTTPException(410, "This organizer is no longer available.")
    if send_code:
        if selected is not None:
            raise HTTPException(422, "Request a code before booking.")
        return _send_code(db, row, token)
    proof = _verify_code(db, digest, token, code)
    with db.get_cursor() as (cur, _):
        cur.execute("""SELECT slot FROM interview_booking_links WHERE account_id=%s AND slot>now()""",
                    (row["account_id"],))
        reserved = {r["slot"] for r in cur.fetchall()}
        local_busy = _busy(cur, row["account_id"], row["organizer_id"])
    account, access = _account(db, owner, row["account_id"])
    zone = row["zone"]
    # Never accept a client-supplied attendee, duration, organizer or arbitrary date.
    choices = {s.isoformat(): s for s in free_slots(access, zone, datetime.now(UTC))
               if s not in reserved and not _overlaps(s, local_busy)}
    if selected is None:
        return {"zone": zone, "slots": list(choices)}
    if not isinstance(selected, str) or selected not in choices:
        raise HTTPException(409, "Choose another available time.")
    slot = choices[selected]
    # Commit a unique reservation BEFORE dispatch. An uncertain provider result
    # leaves a hold for manual reconciliation instead of risking a duplicate.
    try:
        with db.get_cursor() as (cur, _):
            # Recheck after the Outlook round trip. Serialize the handoff
            # from transient holds to the editable SmartHR schedule.
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("booking:" + account,))
            if _overlaps(slot, _busy(cur, account, owner)):
                raise HTTPException(409, "Choose another available time.")
            cur.execute("""UPDATE interview_booking_links b SET slot=%s
                WHERE token_digest=%s AND expires_at>clock_timestamp() AND slot IS NULL AND interview_id IS NULL
                AND code_digest=%s AND attempts<5 AND code_sent_at>clock_timestamp()-interval '10 minutes'
                AND EXISTS (SELECT 1 FROM tenant_companies c WHERE c.id=b.company_id AND c.is_active IS TRUE)
                AND EXISTS (SELECT 1 FROM job_applications a WHERE a.id=b.application_id
                    AND a.company_id=b.company_id AND a.status='shortlisted' AND a.version=b.application_version)
                AND NOT EXISTS (SELECT 1 FROM scheduled_interviews s
                    WHERE s.job_application_id=b.application_id AND s.status='scheduled')
                RETURNING application_id""", (slot, digest, proof))
            if not cur.fetchone():
                raise HTTPException(409, "This interview is no longer available.")
    except IntegrityError:
        raise HTTPException(409, "Choose another available time.") from None
    local = slot.astimezone(ZoneInfo(zone))
    pending = HTTPException(503, "Contact the recruiter to confirm your booking. Do not book again.")
    try:
        event = calendar_service._create_teams_meeting(access, subject="Interview: " + row["title"],
            start_iso=slot.isoformat(), duration_minutes=30, attendee_email=row["normalized_email"], organizer_user="me")
        if not event.get("success") or not event.get("event_id"):
            raise pending
        interview = db.schedule_interview(dict(candidate_name=row["candidate_name"],
            candidate_email=row["normalized_email"], position=row["title"], job_application_id=row["application_id"],
            company_id=company, created_by=owner, interview_type="Video Interview", duration=30,
            interview_date=local.date(), interview_time=local.strftime("%H:%M"), time_zone=zone,
            interviewer=user["email"], notes="", meeting_provider="teams", calendar_account_id=account,
            meeting_event_id=event["event_id"], meeting_join_url=event["join_url"], location=event["join_url"]))
        if not interview:
            raise ValueError("Missing interview")
        with db.get_cursor() as (cur, _):
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("booking:" + account,))
            cur.execute("""UPDATE interview_booking_links SET interview_id=%s,slot=NULL,expires_at=now()
                WHERE token_digest=%s AND slot=%s RETURNING application_id""", (interview, digest, slot))
            if not cur.fetchone():
                raise pending
    except Exception:
        raise pending from None
    return {"booked": True}
