#!/usr/bin/env python3
"""Headless Selenium implementation of the Samad food reservation workflow.

The workflow opens the site, selects the university, logs in, dismisses popups,
opens the upcoming week, waits for the schedule to be published, reserves one
lunch and one dinner per day, verifies every reservation, and reports the final
result through the Pushmore Telegram webhook.

The browser runs headless by default: this version is intended for servers and
Docker, which forces ``HEADLESS=1``. All user-facing events are sent through
:mod:`samad_common.notify`; there is no logging, no console output, and no debug
artifact.
"""

import re
import time

from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    InvalidSessionIdException,
    NoSuchWindowException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

import browser_setup
from samad_common import config, notify
from samad_common.runner import RunResult

# ==========================================
# CONFIGURATION
# ==========================================

SETTINGS = config.load_settings()
USERNAME = SETTINGS.username
PASSWORD = SETTINGS.password
POLL_INTERVAL = SETTINGS.poll_interval
LOCATION_TEXT = SETTINGS.location
MAX_CONSECUTIVE_FAILURES = SETTINGS.max_consecutive_failures

RESERVE_URL = SETTINGS.reserve_url
UNIVERSITY_SEARCH_TEXT = SETTINGS.university_search
UNIVERSITY_NAME = SETTINGS.university_label


def configure(settings):
    """Apply a Settings object to the module-level values used by the flow."""
    global SETTINGS, USERNAME, PASSWORD, POLL_INTERVAL, LOCATION_TEXT
    global LOCATION_LOCATORS, MAX_CONSECUTIVE_FAILURES
    global RESERVE_URL, UNIVERSITY_SEARCH_TEXT, UNIVERSITY_NAME
    SETTINGS = settings
    USERNAME = settings.username
    PASSWORD = settings.password
    POLL_INTERVAL = settings.poll_interval
    LOCATION_TEXT = settings.location
    MAX_CONSECUTIVE_FAILURES = settings.max_consecutive_failures
    LOCATION_LOCATORS = _location_locators(LOCATION_TEXT)
    RESERVE_URL = settings.reserve_url
    UNIVERSITY_SEARCH_TEXT = settings.university_search
    UNIVERSITY_NAME = settings.university_label


def _location_locators(location_text):
    return [
        (By.XPATH, f"//div[contains(@class,'self-list-item')]"
                   f"[.//span[normalize-space(.)='{location_text}']]"),
        (By.XPATH, f"//div[contains(@class,'self-list-item')]"
                   f"[contains(normalize-space(.), '{location_text}')]"),
        (By.XPATH, f"//span[normalize-space(.)='{location_text}']"
                   f"/ancestor::div[contains(@class,'self-list-item')][1]"),
    ]

# --- Selectors given in the project prompt -----------------------------------
USERNAME_XPATH = '//*[@id="root"]/div/div/div[2]/div[1]/div/div[4]/div[3]/input'
# The university dialog is rendered dynamically; its position and generated CSS
# classes (e.g. css-5qv9xe) change, but the placeholder is stable.
UNIVERSITY_SEARCH_PLACEHOLDER = "نام دانشگاه را جستجو کنید..."
# Stable placeholder-based locators only: a fixed absolute XPath can also match
# the login form's own university select and keep login detected forever.
# The dialog lives inside an Ant Design modal; the input is a direct child of
# .ant-modal-body. Generated classes such as css-5qv9xe are deliberately ignored.
UNIVERSITY_SEARCH_LOCATORS = [
    (By.CSS_SELECTOR, f'.ant-modal-body input[placeholder="{UNIVERSITY_SEARCH_PLACEHOLDER}"]'),
    (By.CSS_SELECTOR, f'.ant-modal-wrap input[placeholder="{UNIVERSITY_SEARCH_PLACEHOLDER}"]'),
    (By.CSS_SELECTOR, f'input[placeholder="{UNIVERSITY_SEARCH_PLACEHOLDER}"]'),
    (By.XPATH, f'//input[@placeholder="{UNIVERSITY_SEARCH_PLACEHOLDER}"]'),
    # Tolerate minor placeholder changes of the SEARCH field only. Do NOT match
    # every placeholder containing "دانشگاه": the login form's own university
    # select uses "دانشگاه را انتخاب کنید" and would keep login detected forever.
    (By.CSS_SELECTOR, '.ant-modal-body input[placeholder*="جستجو"]'),
    (By.CSS_SELECTOR, '.ant-modal-wrap input[placeholder*="جستجو"]'),
    (By.CSS_SELECTOR, 'input[placeholder*="جستجو"]'),
    # The exact field the site currently renders, without depending on classes:
    # body > div > div.ant-modal-wrap ... > div.ant-modal-body > input
    (By.CSS_SELECTOR, '.ant-modal-wrap .ant-modal-body > input'),
    (By.CSS_SELECTOR, '.ant-modal-body > input'),
]
PASSWORD_XPATH = '//*[@id="root"]/div/div/div[2]/div[1]/div/div[4]/div[4]/span/input'
LOGIN_BUTTON_XPATH = '//*[@id="root"]/div/div/div[2]/div[1]/div/div[4]/button'

# Popup 1 button: located by its visible text so it works even if the modal
# classes change or the popup is not wrapped in .ant-modal-wrap. Class/absolute
# selectors are kept only as later fallbacks.
FIRST_POPUP_TEXT = "ورود به رابط کاربری دانشجویی"
FIRST_POPUP_LOCATORS = [
    (By.XPATH, f"//button[contains(normalize-space(.), '{FIRST_POPUP_TEXT}')]"),
    (By.XPATH, f"//button[.//span[contains(normalize-space(.), '{FIRST_POPUP_TEXT}')]]"),
    (By.CSS_SELECTOR, ".ant-modal-wrap .ant-modal-body button.app-button-nurture"),
    (By.XPATH, "/html/body/div[3]/div/div[2]/div/div[1]/div/div[2]/div/button[1]"),
]
# Reservation location item: locate by its exact visible text, never by the long
# positional selector or generated classes.
LOCATION_LOCATORS = _location_locators(LOCATION_TEXT)
SECOND_POPUP_LOCATORS = [
    (By.XPATH, "/html/body/div[4]/div/div[2]/div/div[1]/div/div[2]/div/div[2]"),
]

# The prompt's XPath ends in "/svg". In an HTML document an SVG element is in the
# SVG namespace, so a plain "svg" step would not match; name()='svg' does.
NEXT_WEEK_XPATH = (
    '//*[@id="root"]/div/div/div[2]/div[2]/div[1]/div[4]/div/div[3]/*[name()="svg"]'
)

# --- Selectors observed in the HTML snapshot ----------------------------------
CONTENT_CSS = ".reserve-programs-content"
HEADER_DAY_CSS = ".reserve-programs-content .week-days-header .week-day-name span"
# Body day columns = day columns that are NOT inside the sticky header.
BODY_COLUMNS_XPATH = (
    "//*[contains(@class,'reserve-programs-content')]"
    "//*[contains(@class,'reserve-program-col')]"
    "[not(ancestor::*[contains(@class,'week-days-header')])]"
)
MEAL_CARD_CSS = ".program-reserve-item"
ACTIVE_CARD_CLASS = "program-reserve-item-active"
ITEM_NAME_CSS = ".item-name"
ITEM_PRICE_CSS = ".item-price"
SELECTED_COUNT_CSS = ".reserve-selected-count"
RESERVE_BUTTON_CSS = "button.button-reserve"  # given in the prompt
RESERVE_BUTTON_TEXT = "رزرو"

# --- ASSUMPTIONS (standard Ant Design classes; the site uses antd modals) -----
SPINNER_CSS = ".ant-spin-spinning"
MODAL_CSS = ".ant-modal-wrap"
ERROR_MESSAGE_CSS = (
    ".ant-message-error, .ant-notification-notice-error, "
    ".ant-form-item-explain-error, .ant-alert-error"
)
SUCCESS_MESSAGE_CSS = ".ant-message-success, .ant-notification-notice-success"
# ASSUMPTION: optional element that opens the university dialog if it is not open
# on page load. Leave empty unless the first real run shows the dialog is closed.
UNIVERSITY_OPENER_XPATH = ""

# --- Meals --------------------------------------------------------------------
LUNCH = "ناهار"
DINNER = "شام"
MEAL_TYPES = (LUNCH, DINNER)  # only these are ever reserved; anything else is ignored

# --- ASSUMPTION: wording of a possible confirmation dialog after clicking "reserve"
CONFIRM_WORDS = ("تایید", "تأیید", "بله", "رزرو")
FORBIDDEN_BUTTON_WORDS = ("لغو", "حذف", "فروش", "انصراف", "خیر", "بستن")

# --- Statuses -----------------------------------------------------------------
SUCCESS = "SUCCESS"
ALREADY_RESERVED = "ALREADY_RESERVED"
UNAVAILABLE = "UNAVAILABLE"
FAILED = "FAILED"
UNCERTAIN = "UNCERTAIN"
AVAILABLE = "AVAILABLE"  # pre-reservation only
# Another food offered for the same day and meal type. The site allows one
# reservation per day/meal, so these stay untouched on purpose.
ALTERNATIVE = "ALTERNATIVE"
PLANNED = "PLANNED"  # dry-run only: would have been reserved

PUBLISHED = "PUBLISHED"
NOT_PUBLISHED = "NOT_PUBLISHED"
LOADING = "LOADING"

# --- Timeouts (seconds) -------------------------------------------------------
PAGE_LOAD_TIMEOUT = 60
PAGE_STATE_TIMEOUT = 45
ELEMENT_TIMEOUT = 15
LOGIN_TIMEOUT = 45
POPUP_WAIT = 3
POPUP_QUICK_WAIT = 1  # repeat checks: popups are already handled, just probe briefly
POST_LOGIN_POPUP_WAIT = 10  # the student-interface modal may render a few seconds late
LOCATION_WAIT = 8           # time allowed for the location list to render
LOCATION_VERIFY_TIMEOUT = 10
INTERFACE_TIMEOUT = 30
WEEK_TIMEOUT = 30
SCHEDULE_SETTLE_TIMEOUT = 10  # how long to wait for cards before saying "not published"
RESERVE_TIMEOUT = 15
RESERVABLE_WAIT = 30        # other cards can stay locked while the site saves a reservation
ERROR_CLEAR_TIMEOUT = 5     # wait for a previous error toast to disappear
SUBMISSION_SETTLE_POLLS = 2  # consecutive "reserved and not busy" checks before success
# Any of these means the site is still saving the reservation in the background.
BUSY_SELECTOR = ", ".join((
    ".reserve-programs-content .ant-btn-loading",
    ".reserve-programs-content .anticon-loading",
    ".reserve-programs-content .ant-spin-spinning",
    ".reserve-programs-content button[aria-busy='true']",
))
# Remembers which week was shown first (current) and which one is the upcoming week.
WEEK_STATE = {"current": None, "upcoming": None}


class BotError(Exception):
    """Fatal, expected problem (bad config, login failure, wrong week...). Stops the bot."""


# ==========================================
# HELPERS
# ==========================================

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize(text):
    """Unify whitespace, ZWNJ, Arabic/Persian letter variants and digits."""
    text = (text or "").replace("\u200c", " ").replace("\xa0", " ")
    text = text.replace("ي", "ی").replace("ك", "ک").translate(_DIGITS)
    return re.sub(r"\s+", " ", text).strip()


def text_of(element):
    """Visible text of an element (falls back to textContent for hidden ones)."""
    try:
        return normalize(element.text or element.get_attribute("textContent"))
    except StaleElementReferenceException:
        return ""


def wait(driver, timeout, poll_frequency=0.5):
    return WebDriverWait(driver, timeout, poll_frequency=poll_frequency)


def find_displayed(driver, by, selector):
    """Return the first displayed element matching the locator, else None (no waiting)."""
    try:
        for element in driver.find_elements(by, selector):
            if element.is_displayed():
                return element
    except StaleElementReferenceException:
        pass
    return None


def wait_displayed(driver, by, selector, timeout=ELEMENT_TIMEOUT):
    """Wait until a matching element is displayed. Raises TimeoutException."""
    return wait(driver, timeout).until(lambda d: find_displayed(d, by, selector))


def wait_gone(driver, element, timeout=8):
    """Wait until an element is hidden/removed; only warns if it stays."""
    def gone(_):
        try:
            return not element.is_displayed()
        except StaleElementReferenceException:
            return True
    try:
        wait(driver, timeout).until(gone)
    except TimeoutException:
        pass


# ==========================================
# BROWSER
# ==========================================

def initialize_browser(attempts=3):
    """Start the Selenium session (headless by default, enforced in Docker)."""
    try:
        driver = browser_setup.create_driver(attempts=attempts)
    except browser_setup.BrowserSetupError as exc:
        raise BotError(str(exc)) from exc
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT)
    return driver


def navigate_to_website(driver):
    """Open (or reload) the reservation page."""
    driver.get(RESERVE_URL)


def refresh_page_and_wait(driver):
    """Refresh once and wait for the document to finish loading.

    After the first login, the "enter student interface" step can leave the page
    blank. A single refresh reveals the next login/location step.
    """
    driver.refresh()
    try:
        wait(driver, PAGE_LOAD_TIMEOUT).until(
            lambda d: d.execute_script("return document.readyState") in (None, "complete")
        )
        pass
    except WebDriverException:
        pass


# ==========================================
# LOGIN
# ==========================================

def _clickable_search_input(driver):
    """First displayed/enabled university search input, plus its locator, else None."""
    for by, selector in UNIVERSITY_SEARCH_LOCATORS:
        try:
            candidates = driver.find_elements(by, selector)
        except (WebDriverException, StaleElementReferenceException):
            continue
        for element in candidates:
            try:
                if element.is_displayed() and element.is_enabled():
                    return element, (by, selector)
            except StaleElementReferenceException:
                continue
    return None


def wait_for_university_search(driver, timeout=ELEMENT_TIMEOUT):
    """Wait until the dynamically rendered university search input is clickable."""
    return wait(driver, timeout).until(lambda d: _clickable_search_input(d))


def _university_dialog_visible(driver):
    """True when a modal contains the university search input itself.

    The modal wrapper (and unrelated popups) can render before the input. Do NOT
    classify a modal by its text: the post-login promo popup contains the
    university name in its body and would otherwise be mistaken for the university
    picker, blocking login and preventing the popup from ever being dismissed.
    """
    try:
        modals = driver.find_elements(By.CSS_SELECTOR, MODAL_CSS)
    except (WebDriverException, StaleElementReferenceException):
        return False
    for modal in modals:
        try:
            if not modal.is_displayed():
                continue
            for field in modal.find_elements(By.CSS_SELECTOR, "input"):
                placeholder = field.get_attribute("placeholder") or ""
                if (UNIVERSITY_SEARCH_PLACEHOLDER in placeholder
                        or "جستجو" in placeholder):
                    return True
        except StaleElementReferenceException:
            continue
    return False


def find_post_login_button(driver):
    """The 'enter student interface' button of the intermediate modal, if visible."""
    for by, selector in FIRST_POPUP_LOCATORS:
        element = find_displayed(driver, by, selector)
        if element is None:
            continue
        try:
            if element.is_enabled():
                return element
        except StaleElementReferenceException:
            continue
    return None


def is_post_login_modal_visible(driver):
    """True when the post-login 'student interface' modal/button is showing."""
    return find_post_login_button(driver) is not None


def is_login_page(driver):
    """True while the login form or the university dialog is visible.

    The intermediate post-login modal is NOT a login page: it appears after the
    credentials were accepted and its button opens the student interface.
    """
    if is_post_login_modal_visible(driver):
        return False
    return (
        _clickable_search_input(driver) is not None
        or _university_dialog_visible(driver)
        or find_displayed(driver, By.XPATH, USERNAME_XPATH) is not None
    )


def is_logged_in(driver):
    """Logged in = the post-login modal, or no login form plus the schedule/popup."""
    if is_post_login_modal_visible(driver):
        return True
    if is_login_page(driver):
        return False
    return (
        find_displayed(driver, By.CSS_SELECTOR, CONTENT_CSS) is not None
        or find_displayed(driver, By.CSS_SELECTOR, MODAL_CSS) is not None
    )


def select_university(driver):
    try:
        search, (by, selector) = wait_for_university_search(driver, timeout=10)
        pass
    except TimeoutException:
        if not UNIVERSITY_OPENER_XPATH:
            raise BotError(
                "The university search box is not visible. If the dialog must be opened "
                "first, set UNIVERSITY_OPENER_XPATH in bot.py."
            )
        find_displayed(driver, By.XPATH, UNIVERSITY_OPENER_XPATH).click()
        search, (by, selector) = wait_for_university_search(driver)
        pass

    try:
        search.click()
        pass
    except (ElementNotInteractableException, ElementClickInterceptedException):
        try:
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'}); arguments[0].focus();", search
            )
            search.click()
            pass
        except (WebDriverException, StaleElementReferenceException) as retry_exc:
            raise BotError(
                "The university search box was found but could not be clicked: "
                + str(retry_exc).splitlines()[0]
            ) from retry_exc

    try:
        search.clear()
        pass
    except (WebDriverException, StaleElementReferenceException):
        pass

    search.send_keys(UNIVERSITY_SEARCH_TEXT)

    # Text-based locator, as requested (not an absolute XPath).
    option_xpath = f"//li[contains(normalize-space(.), '{UNIVERSITY_NAME}')]"
    try:
        wait_displayed(driver, By.XPATH, option_xpath).click()
        wait(driver, ELEMENT_TIMEOUT).until(
            lambda d: _clickable_search_input(d) is None
        )
    except TimeoutException:
        raise BotError(f"Could not select '{UNIVERSITY_NAME}' from the dropdown.")
    pass


def find_error_message(driver):
    element = find_displayed(driver, By.CSS_SELECTOR, ERROR_MESSAGE_CSS)
    return text_of(element) if element is not None else None


def login(driver):
    select_university(driver)
    try:
        user = wait_displayed(driver, By.XPATH, USERNAME_XPATH)
        user.clear()
        user.send_keys(USERNAME)
        password = wait_displayed(driver, By.XPATH, PASSWORD_XPATH)
        password.clear()
        password.send_keys(PASSWORD)  # never logged
        wait_displayed(driver, By.XPATH, LOGIN_BUTTON_XPATH).click()
    except TimeoutException:
        raise BotError("The login form fields were not found; the page structure may have changed.")

    deadline = time.monotonic() + LOGIN_TIMEOUT
    while time.monotonic() < deadline:
        # Credentials were accepted and the site is showing the intermediate
        # "enter student interface" modal. That is success, not a failed login.
        if is_post_login_modal_visible(driver):
            return
        if is_logged_in(driver):
            return
        error = find_error_message(driver)
        if error is not None:
            raise BotError(f"Login failed. The site says: {error or '(no message)'}. Check USERNAME/PASSWORD.")
        time.sleep(0.5)
    raise BotError(f"Login did not complete within {LOGIN_TIMEOUT}s. Check USERNAME/PASSWORD and the network.")


def wait_for_page_state(driver):
    """Wait until the page shows either the login form ('login') or the app ('reserve').

    Ant Design modals are NOT treated as the reservation page: the university picker
    is itself a modal and must be handled as the login state, otherwise login is
    skipped and the bot only reloads the site forever. The intermediate post-login
    modal is the opposite case: it means the credentials worked and only the
    "enter student interface" button remains to be clicked.
    """
    def state(d):
        if is_post_login_modal_visible(d):
            return "reserve"
        # A location modal/page can contain fields that look login-related. It
        # means authentication is already done, so check it before login.
        if is_location_modal_open(d) or is_location_list_visible(d):
            return "reserve"
        if is_login_page(d):
            return "login"
        if find_displayed(d, By.CSS_SELECTOR, CONTENT_CSS):
            return "reserve"
        return None
    return wait(driver, PAGE_STATE_TIMEOUT).until(state)


# ==========================================
# POPUPS
# ==========================================

def _click_popup(driver, locators, name, timeout=None):
    """Click a popup button once it is displayed AND enabled. Returns True if clicked."""
    wait_seconds = POPUP_WAIT if timeout is None else timeout
    def find(d):
        for by, selector in locators:
            element = find_displayed(d, by, selector)
            if element is None:
                continue
            try:
                if element.is_enabled():
                    return element
            except StaleElementReferenceException:
                continue
        return None
    try:
        button = wait(driver, wait_seconds).until(find)
    except TimeoutException:
        return False
    try:
        button.click()
    except (ElementClickInterceptedException, ElementNotInteractableException):
        driver.execute_script("arguments[0].click();", button)
    wait_gone(driver, button)
    return True


def handle_initial_popups(driver, first_timeout=None, second_timeout=None):
    """Dismiss the two optional popups (each at most once per call).

    Returns True when the student-interface popup was clicked, so the caller can
    perform the single refresh required before the next login step.
    """
    first_clicked = _click_popup(
        driver, FIRST_POPUP_LOCATORS, "first", timeout=first_timeout
    )
    _click_popup(driver, SECOND_POPUP_LOCATORS, "second", timeout=second_timeout)
    return first_clicked


# ==========================================
# LOCATION SELECTION
# ==========================================

def _find_location_item(driver):
    """The configured reservation location item, if it is visible and enabled."""
    for by, selector in LOCATION_LOCATORS:
        element = find_displayed(driver, by, selector)
        if element is None:
            continue
        try:
            if element.is_enabled():
                return element
        except StaleElementReferenceException:
            continue
    return None


def is_location_list_visible(driver):
    """True while the reservation location list is on screen."""
    return (
        find_displayed(driver, By.CSS_SELECTOR, ".self-list-item") is not None
        or _find_location_item(driver) is not None
    )


def is_location_modal_open(driver):
    """True when the location-selection modal itself is already open."""
    if _find_location_item(driver) is not None:
        return True
    return (
        find_displayed(driver, By.CSS_SELECTOR, ".ant-modal-wrap .self-list-item")
        is not None
        or find_displayed(driver, By.CSS_SELECTOR, ".ant-modal-body .self-list-item")
        is not None
    )


def verify_location_selected(driver, item, timeout=LOCATION_VERIFY_TIMEOUT):
    """Wait for evidence that the location was selected."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            classes = set((item.get_attribute("class") or "").lower().split())
            if classes & {"selected", "active", "chosen"}:
                return True
            if (item.get_attribute("aria-selected") or "").lower() == "true":
                return True
            if not item.is_displayed():
                return True  # the list closed, so the selection navigated away
        except StaleElementReferenceException:
            return True
        if find_displayed(driver, By.CSS_SELECTOR, CONTENT_CSS) is not None:
            return True
        time.sleep(0.5)
    return False


def select_location(driver, timeout=None):
    """Select the Viona location by its visible text and verify it was selected."""
    wait_seconds = LOCATION_WAIT if timeout is None else timeout
    try:
        item = wait(driver, wait_seconds).until(lambda d: _find_location_item(d))
    except TimeoutException:
        if is_location_modal_open(driver) or is_location_list_visible(driver):
            raise BotError(
                f"Location list is open but '{LOCATION_TEXT}' was not found."
            )
        return False

    try:
        driver.execute_script(
            "arguments[0].scrollIntoView({block: 'center'});", item
        )
        item.click()
    except (ElementClickInterceptedException, ElementNotInteractableException):
        driver.execute_script("arguments[0].click();", item)

    if not verify_location_selected(driver, item):
        raise BotError(f"Could not verify that location '{LOCATION_TEXT}' was selected.")
    return True


def wait_for_reserve_interface(driver):
    """Wait for the schedule area after login/popups."""
    try:
        wait_displayed(driver, By.CSS_SELECTOR, CONTENT_CSS, timeout=INTERFACE_TIMEOUT)
        pass
    except TimeoutException:
        # ASSUMPTION: login may land on another route; open the reservation page once.
        navigate_to_website(driver)
        if wait_for_page_state(driver) == "login":
            raise BotError("Login did not establish a session (login page is showing again).")
        handle_initial_popups(driver)
        wait_displayed(driver, By.CSS_SELECTOR, CONTENT_CSS, timeout=INTERFACE_TIMEOUT)


# ==========================================
# WEEK NAVIGATION
# ==========================================

def get_displayed_week(driver):
    """Tuple of the day-header texts of the displayed week ('' if not rendered yet)."""
    headers = driver.find_elements(By.CSS_SELECTOR, HEADER_DAY_CSS)
    return tuple(t for t in (text_of(h) for h in headers) if t)


def week_label(week):
    return f"{week[0]} - {week[-1]}" if week else "unknown"


def wait_for_week_header(driver):
    return wait(driver, WEEK_TIMEOUT).until(lambda d: get_displayed_week(d) or None)


def navigate_to_next_week(driver):
    """Click the next-week arrow once and verify that the displayed dates changed."""
    before = wait_for_week_header(driver)
    arrow = wait_displayed(driver, By.XPATH, NEXT_WEEK_XPATH)
    try:
        arrow.click()
    except (ElementClickInterceptedException, ElementNotInteractableException):
        driver.execute_script("arguments[0].click();", arrow)
    after = wait(driver, WEEK_TIMEOUT).until(lambda d: (get_displayed_week(d) != before and get_displayed_week(d)) or None)
    return after


def ensure_upcoming_week(driver):
    """Make sure the upcoming week is shown, clicking 'next' only when needed.

    ASSUMPTION (from the prompt): after a reload the site shows the current week.
    The first week seen is remembered as 'current'; the week shown after one click is
    'upcoming'. If a later page already shows the remembered upcoming week, no click
    is made. Any other week is treated as the (new) current week.
    """
    week = wait_for_week_header(driver)
    if week == WEEK_STATE["upcoming"]:
        return week
    if WEEK_STATE["upcoming"] is not None:
        pass
    upcoming = navigate_to_next_week(driver)
    WEEK_STATE["current"], WEEK_STATE["upcoming"] = week, upcoming
    return upcoming


# ==========================================
# SCHEDULE DETECTION
# ==========================================

def get_day_columns(driver):
    return driver.find_elements(By.XPATH, BODY_COLUMNS_XPATH)


def first_child(parent, css):
    found = parent.find_elements(By.CSS_SELECTOR, css)
    return found[0] if found else None


def read_meal_type(card):
    """Return the card's meal label (e.g. ناهار / شام / another meal) or ''.

    The meal label is the card's bold span. Reading that one element is much
    cheaper than querying and reading every span, and (unlike the card's
    textContent) keeps the spans separated.
    """
    label_element = first_child(card, "span.font-bold")
    if label_element is not None:
        label = text_of(label_element)
        if label in MEAL_TYPES:
            return label
        fallback = label
    else:
        fallback = ""
    for span in card.find_elements(By.CSS_SELECTOR, "span"):
        label = text_of(span)
        if label in MEAL_TYPES:
            return label
        if not fallback:
            fallback = label
    return fallback


def has_meal_cards(driver):
    """True as soon as one lunch/dinner card with a non-empty name is rendered."""
    try:
        cards = driver.find_elements(By.CSS_SELECTOR, f"{CONTENT_CSS} {MEAL_CARD_CSS}")
    except (WebDriverException, StaleElementReferenceException):
        return False
    for card in cards:
        try:
            if read_meal_type(card) not in MEAL_TYPES:
                continue
            name = first_child(card, ITEM_NAME_CSS)
            if name is not None and text_of(name):
                return True
        except StaleElementReferenceException:
            continue
    return False


def is_schedule_published(driver):
    """Classify the displayed week: PUBLISHED, NOT_PUBLISHED or LOADING.

    ALL publication rules live here so they are easy to adjust after the first real
    run. The unpublished state was NOT observed, so it is defined by absence:
      * LOADING       - schedule area or date header not rendered yet, or a spinner shows.
      * PUBLISHED     - at least one lunch/dinner card with a meal name appears.
      * NOT_PUBLISHED - header rendered, no spinner, and no such card appears within
                        SCHEDULE_SETTLE_TIMEOUT seconds.
    """
    if find_displayed(driver, By.CSS_SELECTOR, CONTENT_CSS) is None or not get_displayed_week(driver):
        return LOADING
    try:
        # One check per second is enough while waiting for cards to appear.
        wait(driver, SCHEDULE_SETTLE_TIMEOUT, poll_frequency=1.0).until(has_meal_cards)
        return PUBLISHED
    except TimeoutException:
        if find_displayed(driver, By.CSS_SELECTOR, SPINNER_CSS) is not None:
            return LOADING
        return NOT_PUBLISHED


# ==========================================
# MEALS
# ==========================================

def get_selected_count(card):
    element = first_child(card, SELECTED_COUNT_CSS)
    match = re.search(r"\d+", text_of(element)) if element is not None else None
    return int(match.group()) if match else 0


def is_meal_already_reserved(card):
    """Active card style or a selected-count > 0 means it is already reserved."""
    active = ACTIVE_CARD_CLASS in (card.get_attribute("class") or "").split()
    return active or get_selected_count(card) > 0


def find_reserve_button(card):
    """The card's own 'رزرو' button, or None (SVG icons are deliberately not clicked)."""
    for button in card.find_elements(By.CSS_SELECTOR, RESERVE_BUTTON_CSS):
        if RESERVE_BUTTON_TEXT in text_of(button):
            return button
    return None


def button_is_enabled(button):
    if not (button.is_displayed() and button.is_enabled()):
        return False
    classes = (button.get_attribute("class") or "").split()
    return (
        button.get_attribute("aria-disabled") != "true"
        and "ant-btn-disabled" not in classes
        and "ant-btn-loading" not in classes
    )


def split_day_header(text):
    """'شنبه، 30 آبان 1405' -> ('شنبه', '30 آبان 1405')."""
    parts = re.split(r"[،,]", text, maxsplit=1)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else (text, "")


def get_available_meals(driver):
    """Describe every lunch/dinner card of the displayed week.

    Status is AVAILABLE, ALREADY_RESERVED or UNAVAILABLE; 'reservable' is True only
    for AVAILABLE. Other meal types (e.g. breakfast) are ignored.
    """
    headers = get_displayed_week(driver)
    columns = get_day_columns(driver)
    if headers and len(headers) != len(columns):
        pass

    meals = []
    for day_index, column in enumerate(columns):
        day, date = split_day_header(headers[day_index]) if day_index < len(headers) else (f"Day {day_index + 1}", "")
        for card_index, card in enumerate(column.find_elements(By.CSS_SELECTOR, MEAL_CARD_CSS)):
            meal_type = read_meal_type(card)
            if meal_type not in MEAL_TYPES:
                continue
            name_element = first_child(card, ITEM_NAME_CSS)
            meal_name = text_of(name_element) if name_element is not None else ""
            if not meal_name:
                continue
            price_element = first_child(card, ITEM_PRICE_CSS)

            if is_meal_already_reserved(card):
                status = ALREADY_RESERVED
            else:
                button = find_reserve_button(card)
                status = AVAILABLE if button is not None and button_is_enabled(button) else UNAVAILABLE
            meals.append({
                "date": date, "day": day, "meal_type": meal_type, "meal_name": meal_name,
                "price": text_of(price_element) if price_element is not None else "",
                "status": status, "reservable": status == AVAILABLE,
                "day_index": day_index, "card_index": card_index,  # used to re-find the card
            })
    return meals


def find_card(driver, meal):
    """Re-locate a meal card (elements go stale when the page re-renders).

    The site re-renders the table after every reservation, so indexes can move.
    Match on the day column plus the meal type and food name instead of trusting
    an old position.
    """
    try:
        column = get_day_columns(driver)[meal["day_index"]]
        cards = column.find_elements(By.CSS_SELECTOR, MEAL_CARD_CSS)
    except (IndexError, StaleElementReferenceException):
        return None
    for card in cards:
        try:
            if read_meal_type(card) != meal["meal_type"]:
                continue
            name_element = first_child(card, ITEM_NAME_CSS)
            name = text_of(name_element) if name_element is not None else ""
            if name == meal["meal_name"]:
                return card
        except StaleElementReferenceException:
            continue
    return None


def meal_label(meal):
    return f"{meal['day']} {meal['date']} | {meal['meal_type']} | {meal['meal_name']}"


# ==========================================
# RESERVATION
# ==========================================

def is_submission_pending(driver):
    """True while the site is still saving a reservation (buttons locked/loading).

    A single combined query replaces four separate WebDriver round-trips.
    """
    try:
        elements = driver.find_elements(By.CSS_SELECTOR, BUSY_SELECTOR)
    except (WebDriverException, StaleElementReferenceException):
        return False
    for element in elements:
        try:
            if element.is_displayed():
                return True
        except StaleElementReferenceException:
            continue
    return False


def wait_for_reservable_card(driver, meal, timeout=None):
    """Wait until this meal's card is either reserved or has an enabled reserve button.

    After a successful reservation the site refreshes its program list and locks
    every other reserve control for a moment. Returning too early made the bot
    treat all remaining meals as unavailable, which is why it stopped after one.
    Returns (card, button, ALREADY_RESERVED or None).
    """
    deadline = time.monotonic() + (RESERVABLE_WAIT if timeout is None else timeout)
    card = None
    while True:
        card = find_card(driver, meal)
        if card is not None:
            try:
                if is_meal_already_reserved(card):
                    return card, None, ALREADY_RESERVED
                button = find_reserve_button(card)
                if button is not None and button_is_enabled(button):
                    return card, button, None
            except StaleElementReferenceException:
                card = None
        if time.monotonic() >= deadline:
            return card, None, None
        time.sleep(0.5)


def confirm_dialog_if_open(driver):
    """Click a recognised confirm button of an open dialog. Returns True if one was clicked.

    ASSUMPTION: a confirmation dialog, if any, has a button containing one of
    CONFIRM_WORDS. Buttons with cancel/sell/delete words are never clicked.
    """
    modal = find_displayed(driver, By.CSS_SELECTOR, MODAL_CSS)
    if modal is None:
        return False
    for button in modal.find_elements(By.CSS_SELECTOR, "button"):
        label = text_of(button)
        if (button.is_displayed() and button.is_enabled()
                and any(w in label for w in CONFIRM_WORDS)
                and not any(w in label for w in FORBIDDEN_BUTTON_WORDS)):
            button.click()
            wait_gone(driver, modal)
            return True
    return False


def verify_reservation(driver, meal):
    """Wait for the portal to confirm the reservation and classify the outcome.

    A reserved card is only accepted after the site has finished saving (no
    loading spinner) for several consecutive checks, so the bot never moves on
    while the request is still in flight.

    SUCCESS   - the card shows as reserved after the submission settled.
    FAILED    - an error message appeared, or nothing changed at all.
    UNCERTAIN - something changed (success message or the button vanished) but the
                card never showed a confirmed reservation.
    Also confirms a confirmation dialog if one appears while waiting.
    """
    deadline = time.monotonic() + RESERVE_TIMEOUT
    success_message_seen = False
    dialog_handled = False
    confirmed_checks = 0
    while time.monotonic() < deadline:
        error = find_error_message(driver)
        if error is not None:
            return FAILED
        if find_displayed(driver, By.CSS_SELECTOR, SUCCESS_MESSAGE_CSS) is not None:
            success_message_seen = True
        card = find_card(driver, meal)
        if card is not None:
            try:
                reserved = is_meal_already_reserved(card)
            except StaleElementReferenceException:
                continue
            if reserved and not is_submission_pending(driver):
                confirmed_checks += 1
                if confirmed_checks >= SUBMISSION_SETTLE_POLLS:
                    return SUCCESS
            else:
                confirmed_checks = 0
        if not dialog_handled:
            dialog_handled = confirm_dialog_if_open(driver)
        time.sleep(0.5)

    card = find_card(driver, meal)
    if card is not None:
        try:
            if is_meal_already_reserved(card):
                # It was reserved but the site was still busy for the whole timeout.
                return UNCERTAIN
        except StaleElementReferenceException:
            pass
    button = find_reserve_button(card) if card is not None else None
    if success_message_seen or button is None or not button_is_enabled(button):
        return UNCERTAIN
    return FAILED


def reserve_meal(driver, meal):
    """Reserve one meal (exactly one click, never retried) and return its final status."""
    card = find_card(driver, meal)
    if card is None:
        return FAILED
    # Inspect the CURRENT state right before clicking (idempotency).
    try:
        if is_meal_already_reserved(card):
            return ALREADY_RESERVED
    except StaleElementReferenceException:
        pass

    card, button, already = wait_for_reservable_card(driver, meal)
    if already:
        return ALREADY_RESERVED
    if button is None:
        return UNAVAILABLE

    try:
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", button)
        button.click()
    except (ElementClickInterceptedException, ElementNotInteractableException):
        return FAILED
    result = verify_reservation(driver, meal)
    return result


def wait_for_errors_to_clear(driver, timeout=None):
    """Let a previous error toast disappear so it is not blamed on the next meal."""
    deadline = time.monotonic() + (ERROR_CLEAR_TIMEOUT if timeout is None else timeout)
    while find_error_message(driver) is not None and time.monotonic() < deadline:
        time.sleep(0.5)


def select_reservation_targets(meals):
    """Pick one food per day and meal type (lunch and dinner for every day).

    Every day can offer several foods for the same meal. Reserving them all would
    create duplicates, so one target is chosen per (day, meal type):
      * an already-reserved card wins (nothing to do),
      * otherwise the first reservable card,
      * otherwise the first card (reported as unavailable).
    The other foods are marked ALTERNATIVE and never clicked.
    """
    groups = {}
    order = []
    for meal in meals:
        key = (meal["day_index"], meal["meal_type"])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(meal)

    targets = []
    for key in order:
        group = groups[key]
        chosen = (
            next((m for m in group if m["status"] == ALREADY_RESERVED), None)
            or next((m for m in group if m["status"] == AVAILABLE), None)
            or group[0]
        )
        for meal in group:
            if meal is chosen or meal["status"] == ALREADY_RESERVED:
                continue
            meal["status"] = ALTERNATIVE
        targets.append(chosen)
    return targets


def reserve_all_meals(driver):
    """Reserve lunch and dinner for every day of the displayed week.

    Every target is submitted and confirmed before the next one starts. A failed
    meal is logged and the loop continues with the remaining days/meals.
    """
    if WEEK_STATE["upcoming"] and get_displayed_week(driver) != WEEK_STATE["upcoming"]:
        raise BotError("The displayed week is not the upcoming week; refusing to reserve.")
    meals = get_available_meals(driver)
    targets = select_reservation_targets(meals)
    completed = 0
    for meal in targets:
        if meal["status"] != AVAILABLE:
            continue
        if SETTINGS.dry_run:
            meal["status"] = PLANNED
            completed += 1
            continue
        try:
            wait_for_errors_to_clear(driver)
            meal["status"] = reserve_meal(driver, meal)
        except (NoSuchWindowException, InvalidSessionIdException):
            raise
        except WebDriverException:
            meal["status"] = UNCERTAIN  # state unknown; never retried
        completed += 1
    return meals


# ==========================================
# MONITORING
# ==========================================

def prepare_upcoming_week_page(driver):
    """Reload the page, log in again if the session expired, and show the upcoming week."""
    # If the location modal is already open (e.g. after a refresh in a previous
    # attempt), continue directly with location selection: no reload, no login.
    if is_location_modal_open(driver):
        select_location(driver)
        wait_for_reserve_interface(driver)
        ensure_upcoming_week(driver)
        return

    navigate_to_website(driver)
    state = wait_for_page_state(driver)
    logged_in_now = state == "login"
    if logged_in_now:
        login(driver)

    # The student-interface modal can appear slightly after login returns. On
    # repeat checks there is nothing to dismiss, so only probe briefly instead of
    # spending seconds per poll waiting for popups that will not appear.
    needs_interface_click = logged_in_now or is_post_login_modal_visible(driver)
    if needs_interface_click:
        first_timeout, second_timeout = POST_LOGIN_POPUP_WAIT, POPUP_WAIT
    else:
        first_timeout = second_timeout = POPUP_QUICK_WAIT
    first_popup_clicked = handle_initial_popups(
        driver, first_timeout=first_timeout, second_timeout=second_timeout
    )

    # After entering the student interface the app can stay blank until a refresh.
    # Do it once, before looking for the second login step.
    if first_popup_clicked:
        refresh_page_and_wait(driver)
        if is_location_modal_open(driver):
            pass
        else:
            state = wait_for_page_state(driver)
            if state == "login":
                login(driver)
                handle_initial_popups(driver, first_timeout=POST_LOGIN_POPUP_WAIT)
            elif is_location_modal_open(driver) or is_location_list_visible(driver):
                pass

    select_location(driver)
    wait_for_reserve_interface(driver)
    ensure_upcoming_week(driver)


def monitor_schedule(driver):
    """Check the upcoming week every POLL_INTERVAL seconds; return once it is published."""
    failures = 0
    checks = 0
    last_notice = 0.0
    started = time.monotonic()
    while True:
        checks += 1
        try:
            prepare_upcoming_week_page(driver)
            state = is_schedule_published(driver)
            failures = 0
        except (NoSuchWindowException, InvalidSessionIdException):
            raise  # browser closed or crashed
        except WebDriverException as exc:  # timeouts, network problems, missing elements
            failures += 1
            if failures == 1:
                notify.error("browser schedule check", exc, settings=SETTINGS)
            if failures >= MAX_CONSECUTIVE_FAILURES:
                raise BotError(
                    "Too many consecutive failed checks; the site may be down "
                    "or its structure changed."
                )
            state = LOADING

        target = week_label(WEEK_STATE["upcoming"])
        if state == PUBLISHED:
            meals = get_available_meals(driver)
            targets = select_reservation_targets(meals)
            notify.schedule_available(
                target,
                len(meals),
                settings=SETTINGS,
                details=[meal_label(meal) for meal in targets],
            )
            return
        elapsed = time.monotonic() - started
        if elapsed - last_notice >= 1800:
            notify.schedule_waiting(target, checks, settings=SETTINGS)
            last_notice = elapsed
        # This is a plain blocking sleep: no polling, no browser commands.
        time.sleep(POLL_INTERVAL)


def run_booking(driver, settings=None):
    """Run the full browser workflow and return a shared RunResult."""
    settings = settings or SETTINGS
    configure(settings)
    # A long-running scheduler may book in consecutive weeks. Reset the cached
    # week labels so this run always navigates from the current week to the
    # upcoming one instead of reusing last week's labels.
    WEEK_STATE["current"] = None
    WEEK_STATE["upcoming"] = None
    monitor_schedule(driver)
    target = week_label(WEEK_STATE["upcoming"])
    notify.booking_started(target, settings.dry_run, settings=settings)
    results = reserve_all_meals(driver)
    counts = {
        status: sum(1 for meal in results if meal["status"] == status)
        for status in (SUCCESS, ALREADY_RESERVED, UNAVAILABLE, FAILED, UNCERTAIN,
                       ALTERNATIVE, PLANNED)
    }
    details = [
        f"[{meal['status']}] {meal_label(meal)} {meal.get('price', '')}".strip()
        for meal in results
        if meal["status"] in (SUCCESS, ALREADY_RESERVED, UNAVAILABLE, FAILED,
                              UNCERTAIN, PLANNED)
    ]
    return RunResult(
        target_week=target,
        counts=counts,
        details=details,
        dry_run=settings.dry_run,
    )

