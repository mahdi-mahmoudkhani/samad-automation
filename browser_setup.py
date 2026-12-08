"""Automatic browser and WebDriver detection for headless server runs.

Priority: Google Chrome -> Chromium -> Firefox. Selenium Manager resolves (and
downloads) a compatible WebDriver automatically. Browser selection can be
forced with ``SAMAD_BROWSER=chrome|chromium|firefox``.

The browser runs headless by default, and Docker forces ``HEADLESS=1``. There is
no logging and no console output.
"""

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.selenium_manager import SeleniumManager
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.webdriver.firefox.service import Service as FirefoxService

BROWSER_ENV = "SAMAD_BROWSER"
HEADLESS_ENV = "HEADLESS"

LABELS = {
    "chrome": "Google Chrome",
    "chromium": "Chromium",
    "firefox": "Mozilla Firefox",
}

CANDIDATES = {
    "chrome": (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "google-chrome",
        "google-chrome-stable",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/opt/google/chrome/chrome",
    ),
    "chromium": (
        "chromium",
        "chromium-browser",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
        "/usr/lib/chromium/chromium",
    ),
    "firefox": (
        "/Applications/Firefox.app/Contents/MacOS/firefox",
        "firefox",
        "firefox-esr",
        "/usr/bin/firefox",
        "/usr/bin/firefox-esr",
        "/snap/bin/firefox",
    ),
}

_OVERRIDE_ENVS = {
    "chrome": "SAMAD_CHROME_BINARY",
    "chromium": "SAMAD_CHROMIUM_BINARY",
    "firefox": "SAMAD_FIREFOX_BINARY",
}

_VERSION_RE = re.compile(r"(\d+(?:\.\d+){1,3})")


class BrowserSetupError(Exception):
    """A browser or WebDriver could not be selected/prepared."""


@dataclass(frozen=True)
class Browser:
    kind: str
    name: str
    path: str
    version: str = ""

    @property
    def is_chromium_based(self):
        return self.kind in ("chrome", "chromium")


def _executable(path):
    path = Path(path).expanduser()
    return path.is_file() and os.access(path, os.X_OK)


def _find_in_path(names):
    for name in names:
        found = shutil.which(name)
        if found and _executable(found):
            return str(Path(found).resolve())
    return None


def _candidate_paths(kind):
    for candidate in CANDIDATES[kind]:
        if "/" in candidate:
            if _executable(candidate):
                return str(Path(candidate).expanduser().resolve())
        else:
            found = _find_in_path((candidate,))
            if found:
                return found
    return None


def detect_version(path):
    """Read the browser version without opening a window."""
    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    match = _VERSION_RE.search(f"{result.stdout} {result.stderr}")
    return match.group(1) if match else ""


def _browser_for_kind(kind):
    override = os.environ.get(_OVERRIDE_ENVS[kind], "").strip()
    if override:
        if not _executable(override):
            raise BrowserSetupError(
                f"{_OVERRIDE_ENVS[kind]} points to a missing or non-executable file: {override}"
            )
        path = str(Path(override).expanduser().resolve())
    else:
        path = _candidate_paths(kind)
        if not path:
            return None
    return Browser(kind, LABELS[kind], path, detect_version(path))


def installed_browsers():
    browsers = []
    for kind in ("chrome", "chromium", "firefox"):
        browser = _browser_for_kind(kind)
        if browser is not None:
            browsers.append(browser)
    return browsers


def detect_browser(preferred=None):
    """Pick Chrome, then Chromium, then Firefox; honour a configured choice."""
    preferred = (preferred or os.environ.get(BROWSER_ENV, "auto")).strip().lower()
    aliases = {
        "auto": "auto",
        "chrome": "chrome",
        "google-chrome": "chrome",
        "chromium": "chromium",
        "firefox": "firefox",
        "mozilla": "firefox",
    }
    if preferred not in aliases:
        raise BrowserSetupError(
            f"Invalid {BROWSER_ENV}={preferred!r}; use auto, chrome, chromium, or firefox."
        )
    preferred = aliases[preferred]

    if preferred != "auto":
        browser = _browser_for_kind(preferred)
        if browser is None:
            raise BrowserSetupError(
                f"{LABELS[preferred]} was requested but is not installed. "
                f"Install it or run ./setup.sh on Linux, or unset {BROWSER_ENV} "
                "to use automatic detection."
            )
        return browser

    for kind in ("chrome", "chromium", "firefox"):
        browser = _browser_for_kind(kind)
        if browser is not None:
            return browser

    found = ", ".join(b.name for b in installed_browsers()) or "none"
    raise BrowserSetupError(
        "No supported browser found (Google Chrome, Chromium, or Firefox). "
        f"Detected: {found}. Use the Docker image (it ships Chromium) or install "
        "one of those browsers and rerun."
    )


def resolve_headless(value=None):
    """Resolve whether to add the browser's headless flags.

    Docker deployments keep ``HEADLESS=1``.  A display-capable local host may
    explicitly set ``HEADLESS=0`` for debugging, but the default is headless.
    """
    raw = (str(value) if value is not None else os.environ.get(HEADLESS_ENV, "1")).strip().lower()
    return raw not in ("0", "false", "no", "off", "n")


def _manager_name(browser):
    return "chrome" if browser.is_chromium_based else "firefox"


def _driver_name(browser):
    return "chromedriver" if browser.is_chromium_based else "geckodriver"


def prepare_driver(browser):
    """Ask Selenium Manager for a matching driver, with a PATH fallback."""
    skip_manager = os.environ.get("SAMAD_SKIP_SELENIUM_MANAGER", "").strip().lower()
    if skip_manager in ("1", "true", "yes", "on"):
        fallback = _find_in_path((_driver_name(browser),))
        if fallback:
            return fallback
        raise BrowserSetupError(
            f"SAMAD_SKIP_SELENIUM_MANAGER is set but {_driver_name(browser)} "
            "is not on PATH."
        )
    args = [
        "--browser", _manager_name(browser),
        "--browser-path", browser.path,
        "--timeout", "120",
    ]
    try:
        result = SeleniumManager().binary_paths(args)
        driver_path = result.get("driver_path")
        if driver_path:
            return driver_path
    except Exception as exc:  # network, proxy, unsupported platform, ...
        short = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        fallback = _find_in_path((_driver_name(browser),))
        if fallback:
            return fallback
        raise BrowserSetupError(
            f"Could not obtain a compatible {_driver_name(browser)} for "
            f"{browser.name} {browser.version}. Selenium Manager failed: {short}. "
            "Check internet/proxy access, or install the matching WebDriver manually."
        ) from exc
    fallback = _find_in_path((_driver_name(browser),))
    return fallback


def _headless_enabled():
    return resolve_headless()


def _chrome_options(browser, headless=True):
    options = ChromeOptions()
    options.binary_location = browser.path
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--no-first-run")
    options.add_argument("--no-default-browser-check")
    options.add_argument("--disable-search-engine-choice-screen")
    options.add_argument("--force-device-scale-factor=1")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-background-networking")
    options.add_argument("--disable-component-update")
    options.add_argument("--disable-sync")
    options.add_argument("--metrics-recording-only")
    options.add_argument("--mute-audio")
    options.add_argument("--no-service-autorun")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-features=Translate,MediaRouter,OptimizationHints")
    running_as_root = hasattr(os, "geteuid") and os.geteuid() == 0
    no_sandbox = os.environ.get("SAMAD_NO_SANDBOX", "").strip().lower()
    if running_as_root or no_sandbox in ("1", "true", "yes", "on"):
        options.add_argument("--no-sandbox")
    options.add_experimental_option("prefs", {
        "profile.default_content_setting_values.images": 2,
        "profile.managed_default_content_settings.images": 2,
        "profile.default_content_setting_values.notifications": 2,
        "credentials_enable_service": False,
        "profile.password_manager_enabled": False,
    })
    return options


def _firefox_options(browser, headless=True):
    options = FirefoxOptions()
    options.binary_location = browser.path
    if headless:
        options.add_argument("-headless")
    options.add_argument("--width=1920")
    options.add_argument("--height=1080")
    return options


def create_driver(attempts=3):
    """Detect a browser, prepare its driver, and start a Selenium session."""
    browser = detect_browser()
    headless = _headless_enabled()
    driver_path = prepare_driver(browser)

    last_error = ""
    for attempt in range(1, attempts + 1):
        try:
            if browser.is_chromium_based:
                service = ChromeService(executable_path=driver_path) if driver_path else ChromeService()
                driver = webdriver.Chrome(
                    service=service, options=_chrome_options(browser, headless)
                )
            else:
                service = FirefoxService(executable_path=driver_path) if driver_path else FirefoxService()
                driver = webdriver.Firefox(
                    service=service, options=_firefox_options(browser, headless)
                )
            return driver
        except WebDriverException as exc:
            last_error = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            if attempt < attempts:
                delay = min(2 ** (attempt - 1), 8)
                time.sleep(delay)
    raise BrowserSetupError(
        f"Could not start {browser.name}. Details: {last_error or 'unknown error'}"
    )
