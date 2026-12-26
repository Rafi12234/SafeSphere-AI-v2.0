"""Durable key-rotation scheduling for the local Gemini real-content trial.

Only opaque key-slot IDs and one-way API-key fingerprints are stored. API keys
remain in process memory and are never written to PostgreSQL or logs.
"""
from datetime import timedelta
from math import ceil

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import gemini_demo_transport as transport


def keyring(settings):
    return transport.project_keyring(settings)


def _sync_projects(db, entries):
    """Register only missing slots; never upsert every key on every poll."""
    from hashlib import sha256
    ids = [project_id for project_id, _ in entries]
    existing = set(db.execute(text("""SELECT project_id FROM gemini_project_quota
        WHERE project_id = ANY(:ids)"""), {"ids": ids}).scalars())
    for project_id, api_key in sorted(entries):
        if project_id in existing:
            continue
        db.execute(text("""INSERT INTO gemini_project_quota(project_id,key_fingerprint)
            VALUES(:project_id,:fingerprint) ON CONFLICT(project_id) DO NOTHING"""),
            {"project_id": project_id, "fingerprint": sha256(api_key.encode("utf-8")).hexdigest()})
    # Only reclaim settled reservations. Skip rows currently held by another
    # dispatcher instead of blocking every other key and the API.
    db.execute(text("""WITH stale AS (
        SELECT g.project_id FROM gemini_project_quota g
        JOIN ai_cost_reservations r ON g.active_reservation_id=r.id
        WHERE g.project_id = ANY(:ids) AND r.status NOT IN ('submitted','ambiguous')
        FOR UPDATE OF g SKIP LOCKED
    )
    UPDATE gemini_project_quota g SET active_reservation_id=NULL,updated_at=now()
    FROM stale WHERE g.project_id=stale.project_id"""), {"ids": ids})


def claim_project(engine, settings, reservation_id):
    """Claim the least-recently-used eligible key; one active call per key."""
    entries = keyring(settings)
    interval = settings.gemini_free_project_min_interval_seconds
    with Session(engine) as db:
        _sync_projects(db, entries)
        row = db.execute(text("""SELECT project_id FROM gemini_project_quota
            WHERE project_id = ANY(:project_ids)
              AND active_reservation_id IS NULL
              AND disabled_reason IS NULL
              AND (cooldown_until IS NULL OR cooldown_until <= now())
              AND (last_started_at IS NULL OR
                   last_started_at <= now()-make_interval(secs=>:interval))
            ORDER BY last_started_at ASC NULLS FIRST,project_id
            LIMIT 1 FOR UPDATE SKIP LOCKED"""),
            {"project_ids": [project_id for project_id, _ in entries],
             "interval": interval}).scalar_one_or_none()
        if row is None:
            db.commit()
            return None
        changed = db.execute(text("""UPDATE gemini_project_quota
            SET active_reservation_id=:reservation,last_started_at=now(),updated_at=now()
            WHERE project_id=:project_id AND active_reservation_id IS NULL"""),
            {"reservation": reservation_id, "project_id": row}).rowcount
        if changed != 1:
            raise RuntimeError("Gemini project slot claim was lost")
        db.commit()
    return row, dict(entries)[row]


def release_project(engine, project_id, reservation_id):
    with Session(engine) as db:
        changed = db.execute(text("""UPDATE gemini_project_quota
            SET active_reservation_id=NULL,updated_at=now()
            WHERE project_id=:project_id AND active_reservation_id=:reservation"""),
            {"project_id": project_id, "reservation": reservation_id}).rowcount
        if changed != 1:
            raise RuntimeError("Gemini project slot release did not match its reservation")
        db.commit()


def cool_project(engine, project_id, reservation_id, delay_seconds):
    delay = max(1, min(86400, int(delay_seconds)))
    with Session(engine) as db:
        changed = db.execute(text("""UPDATE gemini_project_quota
            SET active_reservation_id=NULL,
                cooldown_until=GREATEST(COALESCE(cooldown_until,now()),
                    now()+make_interval(secs=>:delay)),
                updated_at=now()
            WHERE project_id=:project_id AND active_reservation_id=:reservation"""),
            {"project_id": project_id, "reservation": reservation_id, "delay": delay}).rowcount
        if changed != 1:
            raise RuntimeError("Gemini project cooldown did not match its reservation")
        db.commit()


def disable_project(engine, project_id, reservation_id, reason):
    safe_reason = "Gemini key or project access rejected"
    with Session(engine) as db:
        changed = db.execute(text("""UPDATE gemini_project_quota
            SET active_reservation_id=NULL,disabled_reason=:reason,updated_at=now()
            WHERE project_id=:project_id AND active_reservation_id=:reservation"""),
            {"project_id": project_id, "reservation": reservation_id,
             "reason": safe_reason}).rowcount
        if changed != 1:
            raise RuntimeError("Gemini project disable did not match its reservation")
        db.commit()


def project_pool_status(engine, settings):
    """Return redacted key-pool counts; never return IDs, keys or fingerprints."""
    entries = keyring(settings)
    interval = settings.gemini_free_project_min_interval_seconds
    # This function is also called from the UI's status endpoint. It must
    # remain strictly read-only, even on the first poll. Unregistered keys
    # are available for registration by the dispatcher when first claimed.
    with Session(engine) as db:
        rows = db.execute(text("""SELECT k.project_id,
                CASE WHEN r.status IN ('submitted','ambiguous')
                    THEN g.active_reservation_id ELSE NULL END AS active_reservation_id,
                g.disabled_reason,g.cooldown_until,g.last_started_at,now() AS server_now
            FROM unnest(CAST(:project_ids AS text[])) AS k(project_id)
            LEFT JOIN gemini_project_quota g ON g.project_id=k.project_id
            LEFT JOIN ai_cost_reservations r ON r.id=g.active_reservation_id"""),
            {"project_ids": [project_id for project_id, _ in entries]}).mappings().all()

    now = rows[0]["server_now"] if rows else None
    available = busy = cooling = disabled = 0
    next_times = []
    for row in rows:
        if row["disabled_reason"]:
            disabled += 1
            continue
        if row["active_reservation_id"] is not None:
            busy += 1
            continue
        eligible_at = row["cooldown_until"] or now
        if row["last_started_at"] is not None:
            eligible_at = max(eligible_at, row["last_started_at"] + timedelta(seconds=interval))
        if eligible_at <= now:
            available += 1
        else:
            cooling += 1
            next_times.append(eligible_at)
    next_seconds = (max(0, ceil((min(next_times) - now).total_seconds()))
                    if next_times and now is not None else None)
    return {"configured": len(entries), "available": available, "busy": busy,
            "cooling_down": cooling, "disabled": disabled,
            "next_available_seconds": next_seconds}
