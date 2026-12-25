"""Scheduling contracts (APP-08): recurring topics + live provider runs."""

from __future__ import annotations

import pytest

from app_helpers import make_app
from services.scheduling import ScheduleService, ScheduleStore, validate_schedule


@pytest.mark.live
def test_create_toggle_run_now_and_delete(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    service: ScheduleService = app.config["SCHEDULE_SERVICE"]
    schedule = service.create(
        topic="energia solar",
        style="blog",
        mode="parallel",
        language="pt-BR",
        include_images=True,
        profile="normal",
        cadence="daily",
        interval_minutes=None,
        at_time="09:00",
        weekday=None,
    )
    assert schedule.id
    assert service.store.get(schedule.id) is not None

    toggled = service.toggle(schedule.id)
    assert toggled.enabled is False
    toggled = service.toggle(schedule.id)
    assert toggled.enabled is True

    run_id = service.run_now(schedule.id)
    assert run_id
    run = app.config["RUN_STORE"].get(run_id)
    assert run is not None and run.status == "completed"
    assert service.store.get(schedule.id).last_run_at

    service.delete(schedule.id)
    assert service.store.get(schedule.id) is None


def test_live_test_profile_can_be_scheduled(tmp_path) -> None:
    app = make_app(tmp_path)
    service = app.config["SCHEDULE_SERVICE"]
    schedule = service.create(
        topic="tema",
        style="blog",
        mode="eco",
        language="pt-BR",
        include_images=True,
        profile="live-test",
        cadence="daily",
        interval_minutes=None,
        at_time="09:00",
        weekday=None,
    )
    assert service.store.get(schedule.id).profile == "live-test"


@pytest.mark.parametrize(
    "fields",
    [
        {"cadence": "interval", "interval_minutes": 0},
        {"cadence": "daily", "at_time": "9h"},
        {"cadence": "daily", "at_time": "25:00"},
        {"cadence": "weekly", "weekday": "domingo", "at_time": "09:00"},
        {"cadence": "nunca", "at_time": "09:00"},
    ],
)
def test_validate_schedule_refuses_bad_cadences(fields) -> None:
    base = {
        "topic": "tema",
        "style": "blog",
        "mode": "parallel",
        "profile": "normal",
        "cadence": fields.get("cadence", "daily"),
        "interval_minutes": fields.get("interval_minutes"),
        "at_time": fields.get("at_time", "09:00"),
        "weekday": fields.get("weekday"),
    }
    with pytest.raises(ValueError):
        validate_schedule(**base)


def test_schedule_store_is_durable(tmp_path) -> None:
    from services.scheduling import Schedule

    store = ScheduleStore(tmp_path / "app.db")
    store.create(Schedule(id="abc", topic="tema", cadence="interval", interval_minutes=30))
    assert store.get("abc").topic == "tema"
    store.update("abc", enabled=False)
    assert store.get("abc").enabled is False
    store.delete("abc")
    assert store.get("abc") is None
