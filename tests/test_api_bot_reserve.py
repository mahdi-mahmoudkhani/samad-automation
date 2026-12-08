"""Focused tests for API reservation outcome classification.

Every network call is mocked; these tests never contact the real Samad service.
"""

from __future__ import annotations

from datetime import date, time, timezone

import pytest
import requests

import api_bot
from api_bot import (
    ALREADY_RESERVED,
    FAILED,
    SUCCESS,
    UNCERTAIN,
    Meal,
    NetworkError,
    SamadAPIError,
    SamadClient,
)
from samad_common.config import Settings


def make_settings(**overrides) -> Settings:
    values = {
        "username": "student",
        "password": "secret",
        "location": "Test Restaurant",
        "pushmore_url": "",
        "timezone_name": "UTC",
        "timezone": timezone.utc,
        "run_time": time(8, 0),
        "reserve_timeout": 0,
    }
    values.update(overrides)
    return Settings(**values)


def make_client(**overrides) -> SamadClient:
    client = SamadClient(make_settings(**overrides))
    client._self_id = 7
    client._week_start = date(2026, 12, 12)
    return client


def make_meal() -> Meal:
    return Meal(
        program_id=101,
        date="2026-12-12",
        day="Saturday",
        meal_type_id=api_bot.LUNCH_ID,
        meal_type="Lunch",
        food_name="Test Food",
        food_type_id=5,
        price=1000,
        status=api_bot.AVAILABLE,
        reservable=True,
        program={},
    )


def reserve_payload(meal: Meal | None = None) -> dict:
    meal = meal or make_meal()
    return {
        "payload": {
            "userWeekReserves": [
                {"selfId": 7, "programId": meal.program_id, "selectedCount": 1}
            ]
        }
    }


def test_successful_reservation_is_success(monkeypatch):
    client = make_client()
    meal = make_meal()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        return {}

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "_wait_verified", lambda target: True)

    assert client.reserve(meal) == SUCCESS
    assert calls == [("POST", "/rest/reserves")]


def test_already_reserved_is_reported(monkeypatch):
    client = make_client()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        raise SamadAPIError("already reserved", status=400)

    monkeypatch.setattr(client, "_request", fake_request)

    assert client.reserve(make_meal()) == ALREADY_RESERVED
    assert calls == [("POST", "/rest/reserves")]


def test_timeout_verified_as_reserved_is_success(monkeypatch):
    client = make_client()
    meal = make_meal()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        raise NetworkError("POST /rest/reserves failed: read timed out")

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "get_programs", lambda *args, **kwargs: reserve_payload(meal))

    assert client.reserve(meal) == SUCCESS
    # Only the original POST was attempted; verification never resubmits.
    assert calls == [("POST", "/rest/reserves")]


def test_timeout_without_verification_is_uncertain(monkeypatch):
    client = make_client()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        raise NetworkError("POST /rest/reserves failed: read timed out")

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(
        client,
        "get_programs",
        lambda *args, **kwargs: {"payload": {"userWeekReserves": []}},
    )

    assert client.reserve(make_meal()) == UNCERTAIN
    assert calls == [("POST", "/rest/reserves")]


def test_connection_failure_during_submission_is_uncertain(monkeypatch):
    client = make_client()

    def raise_connection_error(*args, **kwargs):
        raise requests.ConnectionError("connection reset by peer")

    monkeypatch.setattr(client.session, "request", raise_connection_error)
    monkeypatch.setattr(
        client,
        "get_programs",
        lambda *args, **kwargs: {"payload": {"userWeekReserves": []}},
    )

    assert client.reserve(make_meal()) == UNCERTAIN


@pytest.mark.parametrize("status", [400, 404, 405])
def test_legacy_statuses_trigger_put_fallback(monkeypatch, status):
    client = make_client()
    meal = make_meal()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        if method == "POST":
            raise SamadAPIError(f"legacy deployment: {status}", status=status)
        return {}

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "_wait_verified", lambda target: True)

    assert client.reserve(meal) == SUCCESS
    assert calls == [
        ("POST", "/rest/reserves"),
        ("PUT", f"/rest/reserves/{meal.program_id}/reserve"),
    ]


@pytest.mark.parametrize("status", [401, 403, 409, 422, 500, 503])
def test_definite_http_errors_are_failed_without_fallback(monkeypatch, status):
    client = make_client()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        raise SamadAPIError(f"rejected: {status}", status=status)

    monkeypatch.setattr(client, "_request", fake_request)

    assert client.reserve(make_meal()) == FAILED
    assert calls == [("POST", "/rest/reserves")]


def test_new_mode_does_not_fall_back(monkeypatch):
    client = make_client()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        raise SamadAPIError("rejected", status=400)

    monkeypatch.setattr(client, "_request", fake_request)

    assert client.reserve(make_meal(), mode="new") == FAILED
    assert calls == [("POST", "/rest/reserves")]


def test_ambiguous_outcome_never_submits_duplicate(monkeypatch):
    client = make_client()
    meal = make_meal()
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path))
        raise NetworkError("POST /rest/reserves failed: connection aborted")

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(
        client,
        "get_programs",
        lambda *args, **kwargs: {"payload": {"userWeekReserves": []}},
    )

    assert client.reserve(meal, mode="auto") == UNCERTAIN
    assert calls == [("POST", "/rest/reserves")]
    assert all(method != "PUT" for method, _ in calls)


def test_request_wraps_transport_errors_as_ambiguous(monkeypatch):
    client = make_client()

    def raise_timeout(*args, **kwargs):
        raise requests.Timeout("read timed out")

    monkeypatch.setattr(client.session, "request", raise_timeout)

    with pytest.raises(NetworkError) as info:
        client._request("GET", "/rest/reservations/selfs")

    assert info.value.ambiguous is True
    assert info.value.status == 0


def test_request_keeps_http_status_on_definite_errors(monkeypatch):
    client = make_client()

    class Response:
        status_code = 400
        content = b"{}"
        text = '{"message":"bad request"}'

        def json(self):
            return {"message": "bad request"}

    monkeypatch.setattr(client.session, "request", lambda *args, **kwargs: Response())

    with pytest.raises(SamadAPIError) as info:
        client._request("POST", "/rest/reserves")

    assert info.value.status == 400
    assert info.value.ambiguous is False
