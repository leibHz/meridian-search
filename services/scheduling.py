"""Scheduling — recurring topics on the live pipeline (APP-08).

APScheduler runs in-process (single-process invariant) with a MemoryJobStore;
the durable source of truth is the `schedules` table, re-registered on every
start so a restart never loses a schedule. A scheduled job submits an ordinary
`RunSpec` to the same one-worker JobRunner the form uses — one execution path,
one artifact contract.

Every scheduled run is a live run and spends API quota unattended: the
daily call limit (DAILY_LLM_CALL_LIMIT) and the per-run budget guards are the
only brakes, so size the cadence accordingly. A run whose configuration is
incomplete (missing key/model) is refused by `JobRunner.submit` with the
specific reason.
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.db import WRITE_LOCK, connect, ensure_tables
from app.jobs import RunSpec
from services.presets import KNOWN_STYLES
from services.profiles import PROFILES

CADENCES = ("interval", "daily", "weekly")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Schedule:
    id: str
    topic: str
    style: str = "blog"
    mode: str = "parallel"
    language: str = "pt-BR"
    include_images: bool = True
    profile: str = "normal"
    cadence: str = "daily"
    interval_minutes: int | None = None
    at_time: str | None = None
    weekday: str | None = None
    enabled: bool = True
    created_at: str = field(default_factory=_now)
    last_run_at: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class ScheduleStore:
    """CRUD over the `schedules` table (models own persistence)."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        ensure_tables(self._db_path)

    def create(self, schedule: Schedule) -> None:
        with WRITE_LOCK, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO schedules (
                    id, topic, style, mode, language, include_images, profile,
                    cadence, interval_minutes, at_time, weekday, enabled,
                    created_at, last_run_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    schedule.id, schedule.topic, schedule.style, schedule.mode,
                    schedule.language, int(schedule.include_images),
                    schedule.profile, schedule.cadence, schedule.interval_minutes,
                    schedule.at_time, schedule.weekday, int(schedule.enabled),
                    schedule.created_at, schedule.last_run_at,
                ),
            )
            connection.commit()

    def get(self, schedule_id: str) -> Schedule | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM schedules WHERE id = ?", (schedule_id,)
            ).fetchone()
        return self._from_row(row) if row is not None else None

    def list(self) -> list[Schedule]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM schedules ORDER BY created_at DESC"
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def update(self, schedule_id: str, **fields) -> None:
        allowed = {"enabled", "last_run_at", "topic", "style", "mode"}
        if not fields or set(fields) - allowed:
            raise ValueError("campos de agendamento inválidos")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values())
        values.append(schedule_id)
        with WRITE_LOCK, self._connect() as connection:
            connection.execute(
                f"UPDATE schedules SET {assignments} WHERE id = ?", values
            )
            connection.commit()

    def delete(self, schedule_id: str) -> None:
        with WRITE_LOCK, self._connect() as connection:
            connection.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
            connection.commit()

    def _connect(self) -> sqlite3.Connection:
        return connect(self._db_path)

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Schedule:
        return Schedule(
            id=row["id"],
            topic=row["topic"],
            style=row["style"],
            mode=row["mode"],
            language=row["language"],
            include_images=bool(row["include_images"]),
            profile=row["profile"],
            cadence=row["cadence"],
            interval_minutes=row["interval_minutes"],
            at_time=row["at_time"],
            weekday=row["weekday"],
            enabled=bool(row["enabled"]),
            created_at=row["created_at"],
            last_run_at=row["last_run_at"],
        )


def validate_schedule(
    *,
    topic: str,
    style: str,
    mode: str,
    profile: str,
    cadence: str,
    interval_minutes: int | None,
    at_time: str | None,
    weekday: str | None,
    language: str = "pt-BR",
    include_images: bool = True,
) -> None:
    """Fail-closed validation with direct pt-BR messages (DSGN-07)."""
    if not (topic or "").strip():
        raise ValueError("Informe um tema para o agendamento.")
    if len(topic.strip()) > 500:
        raise ValueError("O tema precisa ter no máximo 500 caracteres.")
    if style not in KNOWN_STYLES:
        raise ValueError("Estilo de relatório desconhecido.")
    if mode not in ("parallel", "eco"):
        raise ValueError("Modo de execução desconhecido.")
    if profile not in PROFILES:
        raise ValueError("Perfil de execução desconhecido.")
    if len(language) > 32:
        raise ValueError("Idioma inválido.")
    if cadence not in CADENCES:
        raise ValueError("Cadência desconhecida.")
    if cadence == "interval":
        if not interval_minutes or int(interval_minutes) < 1:
            raise ValueError("Informe um intervalo em minutos maior que zero.")
    else:
        if not at_time or len(at_time.split(":")) != 2:
            raise ValueError("Informe o horário no formato HH:MM.")
        hour, minute = at_time.split(":", 1)
        if not (hour.isdigit() and minute.isdigit() and 0 <= int(hour) < 24 and 0 <= int(minute) < 60):
            raise ValueError("Informe o horário no formato HH:MM.")
    if cadence == "weekly" and weekday not in WEEKDAYS:
        raise ValueError("Escolha um dia da semana válido.")


class ScheduleService:
    """APScheduler wiring over the durable schedule rows (one run path)."""

    def __init__(self, *, store: ScheduleStore, job_runner, settings) -> None:
        self.store = store
        self.job_runner = job_runner
        self.settings = settings
        self._scheduler = None

    def start(self) -> None:
        """Register every persisted schedule and start the background scheduler."""
        from apscheduler.schedulers.background import BackgroundScheduler

        if self._scheduler is not None:
            return
        self._scheduler = BackgroundScheduler()
        for schedule in self.store.list():
            if schedule.enabled:
                self._register(schedule)
        self._scheduler.start()

    def shutdown(self) -> None:
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None

    def create(self, **fields) -> Schedule:
        validate_schedule(**fields)
        schedule = Schedule(id=uuid.uuid4().hex[:12], **fields)
        self.store.create(schedule)
        if schedule.enabled:
            self._register(schedule)
        return schedule

    def toggle(self, schedule_id: str) -> Schedule | None:
        schedule = self.store.get(schedule_id)
        if schedule is None:
            return None
        self.store.update(schedule_id, enabled=not schedule.enabled)
        updated = self.store.get(schedule_id)
        if updated is not None:
            if updated.enabled:
                self._register(updated)
            else:
                self._remove(updated.id)
        return updated

    def delete(self, schedule_id: str) -> None:
        self._remove(schedule_id)
        self.store.delete(schedule_id)

    def run_now(self, schedule_id: str) -> str | None:
        """Submit one run for a schedule immediately (live providers)."""
        schedule = self.store.get(schedule_id)
        if schedule is None:
            return None
        run = self.job_runner.submit(
            RunSpec(
                topic=schedule.topic,
                style=schedule.style,
                mode=schedule.mode,
                language=schedule.language,
                include_images=schedule.include_images,
                profile=schedule.profile,
            )
        )
        self.store.update(schedule_id, last_run_at=_now())
        return run.id

    # ---------- internals ----------

    def _register(self, schedule: Schedule) -> None:
        if self._scheduler is None:
            return
        from apscheduler.triggers.cron import CronTrigger
        from apscheduler.triggers.interval import IntervalTrigger

        trigger = None
        if schedule.cadence == "interval":
            trigger = IntervalTrigger(minutes=int(schedule.interval_minutes or 60))
        else:
            hour, minute = (schedule.at_time or "09:00").split(":", 1)
            if schedule.cadence == "daily":
                trigger = CronTrigger(hour=int(hour), minute=int(minute))
            else:
                trigger = CronTrigger(
                    day_of_week=schedule.weekday or "mon",
                    hour=int(hour),
                    minute=int(minute),
                )
        self._scheduler.add_job(
            self.run_now,
            trigger=trigger,
            args=[schedule.id],
            id=schedule.id,
            replace_existing=True,
        )

    def _remove(self, schedule_id: str) -> None:
        if self._scheduler is not None:
            try:
                self._scheduler.remove_job(schedule_id)
            except Exception:
                pass
