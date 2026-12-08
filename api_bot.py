"""API-only Samad reservation implementation.

This version talks directly to the portal's REST API.  It does not import
Selenium, Playwright, or any browser package.  The flow is intentionally the
same as the Selenium version:

* authenticate with the OAuth2 password grant;
* find the configured self (reservation location);
* wait for the upcoming week's lunch/dinner programs;
* choose one program per day and meal type;
* reserve, then verify through the server's own ``userWeekReserves`` list.

All reporting goes through :mod:`samad_common.notify`; nothing is printed or
written to a log file.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, Optional

import requests

from samad_common import config, notify
from samad_common.config import Settings, target_week_start, week_label
from samad_common.runner import RunResult

BASIC_AUTH = "c2FtYWQtbW9iaWxlOnNhbWFkLW1vYmlsZS1zZWNyZXQ="
LUNCH_ID = 2
DINNER_ID = 3
MEAL_IDS = (LUNCH_ID, DINNER_ID)

SUCCESS = "SUCCESS"
ALREADY_RESERVED = "ALREADY_RESERVED"
UNAVAILABLE = "UNAVAILABLE"
FAILED = "FAILED"
UNCERTAIN = "UNCERTAIN"
AVAILABLE = "AVAILABLE"
ALTERNATIVE = "ALTERNATIVE"
PLANNED = "PLANNED"


class SamadAPIError(Exception):
    """An API request failed or returned an unusable payload.

    ``status`` is the HTTP status code when the server actually answered.
    ``ambiguous`` is true only when the request may have reached the server
    without a usable response, so its processing outcome cannot be known.
    """

    def __init__(self, message: str, status: int = 0, *, ambiguous: bool = False):
        super().__init__(message)
        self.status = status
        self.ambiguous = ambiguous


class NetworkError(SamadAPIError):
    """The request failed before a complete response was received.

    Connection failures and timeouts fall here: the server may already have
    processed the request, so callers must verify instead of assuming failure.
    """

    def __init__(self, message: str):
        super().__init__(message, status=0, ambiguous=True)


class AuthError(SamadAPIError):
    """Authentication failed (wrong credentials, expired account, ...)."""


class ScheduleNotPublished(SamadAPIError):
    """The target week never became available within the configured wait."""


@dataclass
class Meal:
    program_id: int
    date: str
    day: str
    meal_type_id: int
    meal_type: str
    food_name: str
    food_type_id: int
    price: int
    status: str
    reservable: bool
    program: dict

    @property
    def label(self) -> str:
        return f"{self.day} {self.date} | {self.meal_type} | {self.food_name}"


def _norm_name(value: str) -> str:
    text = (value or "").replace("\u200c", "").replace("\xa0", " ")
    text = text.replace("ي", "ی").replace("ك", "ک")
    return "".join(text.split())


def _message_from(response: requests.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        for key in ("messageFa", "message", "error_description", "error"):
            value = data.get(key)
            if value:
                return str(value)
    text = (response.text or "").strip()
    return text[:300] if text else f"HTTP {response.status_code}"


def _is_already_reserved(exc: SamadAPIError) -> bool:
    """Whether the server's error text says the meal is already reserved."""
    text = str(exc).lower()
    return "already" in text or "قبلا" in text or "تکراری" in text


class SamadClient:
    """Small, dependency-light REST client for the IUST Samad portal."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "SamadAutomation/2.0",
        })
        self.token = ""
        self._self_id: Optional[int] = None
        self._week_start: Optional[date] = None

    def _url(self, path: str) -> str:
        return f"{self.settings.api_base.rstrip('/')}{path}"

    def login(self) -> None:
        data = {
            "username": self.settings.username,
            "password": self.settings.password,
            "captchaText": "",
            "validation": "",
            "nonce": "",
            "grant_type": "password",
            "scope": "read write",
        }
        headers = {
            "Authorization": f"Basic {BASIC_AUTH}",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }
        try:
            response = self.session.post(
                self._url("/oauth/token"),
                data=data,
                headers=headers,
                timeout=self.settings.reserve_timeout,
            )
        except requests.RequestException as exc:
            raise AuthError(f"could not reach the login endpoint: {exc}") from exc
        if response.status_code != 200:
            raise AuthError(
                f"login rejected ({response.status_code}): {_message_from(response)}",
                status=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AuthError("login returned a non-JSON response") from exc
        token = payload.get("access_token")
        if not token:
            raise AuthError("login response did not contain an access token")
        self.token = str(token)
        self.session.headers.update({"Authorization": f"Bearer {self.token}"})

    def _request(self, method: str, path: str, **kwargs):
        timeout = kwargs.pop("timeout", self.settings.reserve_timeout)
        for attempt in range(2):
            try:
                response = self.session.request(
                    method, self._url(path), timeout=timeout, **kwargs
                )
            except requests.RequestException as exc:
                raise NetworkError(f"{method} {path} failed: {exc}") from exc
            if response.status_code == 401 and attempt == 0:
                self.login()
                continue
            if response.status_code >= 400:
                raise SamadAPIError(
                    f"{method} {path} returned {response.status_code}: "
                    f"{_message_from(response)}",
                    status=response.status_code,
                )
            if not response.content:
                return {}
            try:
                return response.json()
            except ValueError as exc:
                raise SamadAPIError(
                    f"{method} {path} returned a non-JSON response",
                    ambiguous=True,
                ) from exc
        raise SamadAPIError(f"{method} {path} failed after re-authentication")

    def get_selfs(self) -> list[dict]:
        data = self._request("GET", "/rest/reservations/selfs")
        payload = data.get("payload") if isinstance(data, dict) else None
        return payload if isinstance(payload, list) else []

    def find_self(self, location: str, restaurant_id: Optional[int] = None) -> dict:
        selfs = self.get_selfs()
        if restaurant_id is not None:
            for item in selfs:
                try:
                    if int(item.get("id")) == int(restaurant_id):
                        return item
                except (TypeError, ValueError):
                    continue
            raise SamadAPIError(
                f"RESTAURANT_ID={restaurant_id} was not found in the portal's "
                "reservation locations"
            )
        wanted = _norm_name(location)
        for item in selfs:
            if _norm_name(str(item.get("name", ""))) == wanted:
                return item
        names = ", ".join(str(item.get("name", "")) for item in selfs[:20])
        raise SamadAPIError(
            f"reservation location '{location}' was not found. "
            f"Available locations include: {names or '(none)'}"
        )

    def get_programs(self, self_id: int, week_start: date) -> dict:
        week = f"{week_start.isoformat()}+00:00:00"
        path = (
            f"/rest/reservations/programs/v2?selfId={int(self_id)}"
            f"&weekStartDate={week}"
        )
        data = self._request("GET", path)
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _payload(data: dict) -> dict:
        payload = data.get("payload") if isinstance(data, dict) else None
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def has_meals(data: dict) -> bool:
        payload = SamadClient._payload(data)
        for day in payload.get("selfWeekPrograms") or []:
            if not isinstance(day, list):
                continue
            for program in day:
                if not isinstance(program, dict):
                    continue
                if program.get("mealTypeId") not in MEAL_IDS:
                    continue
                if program.get("hideInPanel"):
                    continue
                if program.get("programId") and program.get("foodName"):
                    return True
        return False

    @staticmethod
    def reserved_ids(data: dict, self_id: int) -> set[int]:
        payload = SamadClient._payload(data)
        ids: set[int] = set()
        for reserve in payload.get("userWeekReserves") or []:
            if not isinstance(reserve, dict):
                continue
            try:
                if int(reserve.get("selfId", -1)) != int(self_id):
                    continue
                if int(reserve.get("selectedCount", 0)) <= 0:
                    continue
                ids.add(int(reserve.get("programId")))
            except (TypeError, ValueError):
                continue
        return ids

    @staticmethod
    def _food_option(program: dict) -> dict:
        """Merge the first visible ``programFoodTypes`` entry over its program.

        The portal returns a program with a nested ``programFoodTypes`` list.
        Older responses already put the food name and type on the program
        itself.  Using a merged view supports both shapes without guessing new
        endpoints.
        """
        merged = dict(program)
        for option in program.get("programFoodTypes") or []:
            if not isinstance(option, dict) or option.get("hideInPanel"):
                continue
            # The nested entry describes the concrete food type (foodTypeId,
            # price, counts) and is authoritative when present.  Program-level
            # identity fields are kept when the nested value is null.
            for key, value in option.items():
                if value is not None:
                    merged[key] = value
            if option.get("foodNames"):
                merged["foodName"] = option.get("foodNames")
            elif option.get("foodName"):
                merged["foodName"] = option.get("foodName")
            break
        if not merged.get("foodName") and merged.get("foodNames"):
            merged["foodName"] = merged.get("foodNames")
        return merged

    @staticmethod
    def build_meals(data: dict, self_id: int) -> list[Meal]:
        payload = SamadClient._payload(data)
        reserved = SamadClient.reserved_ids(data, self_id)
        meals: list[Meal] = []
        for day in payload.get("selfWeekPrograms") or []:
            if not isinstance(day, list):
                continue
            for program in day:
                if not isinstance(program, dict) or program.get("hideInPanel"):
                    continue
                meal_id = program.get("mealTypeId")
                if meal_id not in MEAL_IDS:
                    continue
                food = SamadClient._food_option(program)
                food_name = str(food.get("foodName") or "").strip()
                program_id = food.get("programId")
                if not food_name or not program_id:
                    continue
                try:
                    program_id = int(program_id)
                    meal_id = int(meal_id)
                    food_type_id = int(food.get("foodTypeId") or 0)
                    price = int(food.get("price") or 0)
                except (TypeError, ValueError):
                    continue
                if program_id in reserved:
                    status = ALREADY_RESERVED
                else:
                    total = food.get("validTotalCount")
                    maximum = food.get("validMaxCount")
                    try:
                        total_ok = total is None or int(total) > 0
                        maximum_ok = maximum is None or int(maximum) > 0
                    except (TypeError, ValueError):
                        total_ok = maximum_ok = False
                    reservable = (
                        not food.get("reserveRuleViolated")
                        and total_ok
                        and maximum_ok
                    )
                    status = AVAILABLE if reservable else UNAVAILABLE
                meals.append(Meal(
                    program_id=program_id,
                    date=str(food.get("date") or ""),
                    day=str(food.get("dayTranslated") or ""),
                    meal_type_id=meal_id,
                    meal_type=str(food.get("mealTypeName") or ""),
                    food_name=food_name,
                    food_type_id=food_type_id,
                    price=price,
                    status=status,
                    reservable=status == AVAILABLE,
                    program=food,
                ))
        return meals

    @staticmethod
    def select_targets(meals: Iterable[Meal]) -> list[Meal]:
        groups: dict[tuple[str, int], list[Meal]] = {}
        order: list[tuple[str, int]] = []
        for meal in meals:
            key = (meal.date, meal.meal_type_id)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(meal)

        targets: list[Meal] = []
        for key in order:
            group = groups[key]
            chosen = (
                next((m for m in group if m.status == ALREADY_RESERVED), None)
                or next((m for m in group if m.status == AVAILABLE), None)
                or group[0]
            )
            for meal in group:
                if meal is chosen or meal.status == ALREADY_RESERVED:
                    continue
                meal.status = ALTERNATIVE
            targets.append(chosen)
        return targets

    def reserve(self, meal: Meal, mode: str = "auto") -> str:
        """Submit one reservation and verify it through the server.

        Returns SUCCESS, ALREADY_RESERVED, FAILED, or UNCERTAIN.  A timeout,
        connection failure, or other ambiguous response is always UNCERTAIN
        unless a verification read confirms the reservation; it is never
        resubmitted, because the request may have been processed by the server.
        """
        mode = (mode or "auto").lower()
        if mode in ("auto", "new"):
            try:
                self._request(
                    "POST",
                    "/rest/reserves",
                    json={
                        "programId": meal.program_id,
                        "app": "MOBILE_APP",
                        "count": 1,
                    },
                )
                return SUCCESS if self._wait_verified(meal) else UNCERTAIN
            except SamadAPIError as exc:
                if _is_already_reserved(exc):
                    return ALREADY_RESERVED
                if exc.ambiguous:
                    # The request may have reached the server.  Verify with the
                    # portal's own reserves list, but never fall through to the
                    # legacy endpoint or resubmit: that could create a duplicate.
                    return SUCCESS if self._wait_verified(meal) else UNCERTAIN
                if mode == "new" or exc.status not in (400, 404, 405):
                    return FAILED
                # Fall through to the legacy endpoint for older deployments.
        body = {
            "foodTypeId": meal.food_type_id,
            "mealTypeId": meal.meal_type_id,
            "selectedCount": 1,
            "freeFoodSelected": False,
            "selected": True,
        }
        try:
            self._request(
                "PUT",
                f"/rest/reserves/{meal.program_id}/reserve",
                json=body,
            )
            return SUCCESS if self._wait_verified(meal) else UNCERTAIN
        except SamadAPIError as exc:
            if _is_already_reserved(exc):
                return ALREADY_RESERVED
            if exc.ambiguous:
                return SUCCESS if self._wait_verified(meal) else UNCERTAIN
            return FAILED

    def _wait_verified(self, meal: Meal, timeout: Optional[int] = None) -> bool:
        if self._self_id is None or self._week_start is None:
            return False
        deadline = time.monotonic() + (
            timeout if timeout is not None else self.settings.reserve_timeout
        )
        while True:
            try:
                data = self.get_programs(
                    self._self_id,
                    self._week_start,
                )
                if meal.program_id in self.reserved_ids(data, self._self_id):
                    return True
            except SamadAPIError:
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(1)


def wait_for_schedule(
    client: SamadClient,
    self_id: int,
    week_start: date,
    settings: Settings,
) -> dict:
    """Poll until the target week has at least one lunch/dinner program."""
    deadline = datetime.now(settings.timezone).timestamp() + settings.max_wait_minutes * 60
    checks = 0
    last_notice = 0.0
    started = time.monotonic()
    consecutive_errors = 0
    while True:
        checks += 1
        try:
            data = client.get_programs(self_id, week_start)
            consecutive_errors = 0
            if client.has_meals(data):
                meals = client.build_meals(data, self_id)
                notify.schedule_available(
                    week_label(week_start),
                    len(meals),
                    settings=settings,
                    details=[meal.label for meal in client.select_targets(meals)],
                )
                return data
        except AuthError:
            raise
        except SamadAPIError as exc:
            consecutive_errors += 1
            if consecutive_errors == 1:
                notify.error("API schedule check", exc, settings=settings)
            if consecutive_errors >= settings.max_consecutive_failures:
                raise SamadAPIError(
                    "too many consecutive API schedule failures"
                ) from exc

        if datetime.now(settings.timezone).timestamp() >= deadline:
            raise ScheduleNotPublished(
                f"the schedule for {week_label(week_start)} was not published "
                f"within {settings.max_wait_minutes} minutes"
            )
        elapsed = time.monotonic() - started
        if elapsed - last_notice >= 1800:
            notify.schedule_waiting(week_label(week_start), checks, settings=settings)
            last_notice = elapsed
        time.sleep(settings.poll_interval)


def _counts(meals: Iterable[Meal]) -> dict[str, int]:
    result = {
        SUCCESS: 0,
        ALREADY_RESERVED: 0,
        UNAVAILABLE: 0,
        FAILED: 0,
        UNCERTAIN: 0,
        ALTERNATIVE: 0,
        PLANNED: 0,
    }
    for meal in meals:
        result[meal.status] = result.get(meal.status, 0) + 1
    return result


def _details(meals: Iterable[Meal]) -> list[str]:
    return [
        f"[{meal.status}] {meal.label} {meal.price}".strip()
        for meal in meals
        if meal.status in (SUCCESS, ALREADY_RESERVED, UNAVAILABLE, FAILED,
                           UNCERTAIN, PLANNED)
    ]


def run_booking(settings: Optional[Settings] = None) -> RunResult:
    """Run one API booking cycle and return a shared RunResult."""
    settings = settings or config.load_settings()
    if not settings.credentials_present:
        message = "Missing credentials: " + ", ".join(settings.missing_credentials)
        notify.error("configuration", message, settings=settings)
        return RunResult(error=message, schedule_found=False)

    today = datetime.now(settings.timezone).date()
    week_start = target_week_start(today, settings.target_week_mode)
    target = week_label(week_start)
    client = SamadClient(settings)

    try:
        client.login()
        self_item = client.find_self(settings.location, settings.restaurant_id)
        self_id = int(self_item["id"])
        data = wait_for_schedule(client, self_id, week_start, settings)
        notify.booking_started(target, settings.dry_run, settings=settings)

        meals = client.build_meals(data, self_id)
        targets = client.select_targets(meals)
        if not targets:
            notify.booking_result(
                target, _counts(meals), _details(meals), settings.dry_run,
                settings=settings,
            )
            return RunResult(
                target_week=target,
                counts=_counts(meals),
                details=_details(meals),
                dry_run=settings.dry_run,
            )

        client._self_id = self_id
        client._week_start = week_start
        for meal in targets:
            if meal.status == ALREADY_RESERVED:
                continue
            if meal.status == UNAVAILABLE:
                continue
            if meal.status != AVAILABLE:
                continue
            if settings.dry_run:
                meal.status = PLANNED
                continue
            try:
                meal.status = client.reserve(meal, settings.reserve_mode)
            except Exception as exc:  # one meal must never abort the others
                notify.error(f"reserve {meal.label}", exc, settings=settings)
                meal.status = UNCERTAIN
            time.sleep(max(0.0, settings.reserve_delay))

        counts = _counts(meals)
        details = _details(meals)
        notify.booking_result(
            target, counts, details, settings.dry_run, settings=settings
        )
        return RunResult(
            target_week=target,
            counts=counts,
            details=details,
            dry_run=settings.dry_run,
        )
    except (AuthError, ScheduleNotPublished, SamadAPIError) as exc:
        notify.error("API booking run", exc, settings=settings)
        return RunResult(target_week=target, error=str(exc), schedule_found=False)
    except Exception as exc:
        notify.error("API booking run", exc, settings=settings)
        return RunResult(
            target_week=target,
            error=f"{type(exc).__name__}: {exc}",
            schedule_found=False,
        )
