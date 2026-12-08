#!/usr/bin/env bash
# Prepare this reservation bot on a fresh Linux server.
# Usage: ./setup.sh [--browser=auto|chrome|chromium|firefox] [--no-browser]
set -euo pipefail

cd "$(dirname "$0")"

INSTALL_BROWSER=1
BROWSER_CHOICE="${SAMAD_BROWSER:-auto}"

for arg in "$@"; do
    case "$arg" in
        --browser=*) BROWSER_CHOICE="${arg#*=}" ;;
        --browser) echo "Use --browser=chrome|chromium|firefox|auto" >&2; exit 2 ;;
        --no-browser|--skip-browser) INSTALL_BROWSER=0 ;;
        -h|--help)
            cat <<'EOF'
Usage: ./setup.sh [options]

  --browser=auto|chrome|chromium|firefox  Browser preference (default: auto)
  --no-browser                            Do not install a browser
  --help                                  Show this help

The script installs Python/venv, Python dependencies, a browser when needed,
and lets Selenium Manager download a compatible WebDriver.
EOF
            exit 0
            ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

case "$BROWSER_CHOICE" in
    auto|chrome|chromium|firefox) ;;
    *) echo "Invalid browser choice: $BROWSER_CHOICE" >&2; exit 2 ;;
esac

if [[ "$(uname -s)" != "Linux" ]]; then
    echo "This setup script is for Linux. On macOS use ./run.sh." >&2
    exit 1
fi

if [[ "${EUID}" -eq 0 ]]; then
    SUDO=()
elif command -v sudo >/dev/null 2>&1; then
    SUDO=(sudo)
else
    echo "ERROR: root privileges or sudo are required to install system packages." >&2
    echo "Install Python 3.10+, a supported browser, and rerun this script." >&2
    exit 1
fi

run_root() {
    if [[ ${#SUDO[@]} -gt 0 ]]; then
        "${SUDO[@]}" "$@"
    else
        "$@"
    fi
}

detect_pm() {
    local pm
    for pm in apt-get dnf yum pacman zypper apk; do
        if command -v "$pm" >/dev/null 2>&1; then
            echo "$pm"
            return 0
        fi
    done
    return 1
}

PM="$(detect_pm)" || {
    echo "ERROR: unsupported Linux distribution (no apt/dnf/yum/pacman/zypper/apk)." >&2
    exit 1
}

echo "Detected package manager: $PM"

install_base_packages() {
    case "$PM" in
        apt-get)
            run_root env DEBIAN_FRONTEND=noninteractive apt-get update
            run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y \
                python3 python3-venv python3-pip ca-certificates curl wget
            run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y \
                fonts-noto-core >/dev/null 2>&1 || \
                echo "Note: optional font packages were not installed."
            ;;
        dnf|yum)
            run_root "$PM" install -y python3 python3-pip ca-certificates curl wget
            run_root "$PM" install -y google-noto-sans-fonts >/dev/null 2>&1 || \
                echo "Note: optional font packages were not installed."
            ;;
        pacman)
            run_root pacman -Sy --needed --noconfirm python python-pip ca-certificates curl wget
            run_root pacman -S --needed --noconfirm noto-fonts >/dev/null 2>&1 || \
                echo "Note: optional font packages were not installed."
            ;;
        zypper)
            run_root zypper --non-interactive install python3 python3-pip python3-virtualenv \
                ca-certificates curl wget
            run_root zypper --non-interactive install noto-sans-fonts >/dev/null 2>&1 || \
                echo "Note: optional font packages were not installed."
            ;;
        apk)
            run_root apk add --no-cache python3 py3-pip ca-certificates curl wget
            run_root apk add --no-cache font-noto >/dev/null 2>&1 || \
                echo "Note: optional font packages were not installed."
            ;;
    esac
}

has_cmd() {
    command -v "$1" >/dev/null 2>&1
}

has_chrome() {
    has_cmd google-chrome || has_cmd google-chrome-stable || [[ -x /opt/google/chrome/chrome ]]
}

has_chromium() {
    has_cmd chromium || has_cmd chromium-browser || [[ -x /snap/bin/chromium ]]
}

has_firefox() {
    has_cmd firefox || has_cmd firefox-esr
}

browser_available() {
    case "$BROWSER_CHOICE" in
        chrome) has_chrome ;;
        chromium) has_chromium ;;
        firefox) has_firefox ;;
        auto) has_chrome || has_chromium || has_firefox ;;
    esac
}

install_chrome_deb() {
    local arch tmp url
    arch="$(dpkg --print-architecture 2>/dev/null || true)"
    if [[ "$arch" != "amd64" && "$arch" != "arm64" ]]; then
        echo "Google Chrome .deb is unavailable for architecture '$arch'." >&2
        return 1
    fi
    url="https://dl.google.com/linux/direct/google-chrome-stable_current_${arch}.deb"
    tmp="$(mktemp --suffix=.deb)"
    echo "Downloading Google Chrome..."
    if ! curl -fsSL "$url" -o "$tmp"; then
        rm -f "$tmp"
        return 1
    fi
    if ! run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "$tmp"; then
        run_root dpkg -i "$tmp" || true
        run_root env DEBIAN_FRONTEND=noninteractive apt-get -f install -y || true
    fi
    rm -f "$tmp"
    has_chrome
}

install_chromium() {
    case "$PM" in
        apt-get)
            run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y chromium || \
                run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y chromium-browser || \
                { has_cmd snap && run_root snap install chromium; }
            ;;
        dnf|yum) run_root "$PM" install -y chromium ;;
        pacman) run_root pacman -S --needed --noconfirm chromium ;;
        zypper) run_root zypper --non-interactive install chromium ;;
        apk) run_root apk add --no-cache chromium
             run_root apk add --no-cache chromium-chromedriver 2>/dev/null || true ;;
    esac
    has_chromium
}

install_firefox() {
    case "$PM" in
        apt-get) run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y firefox ;;
        dnf|yum) run_root "$PM" install -y firefox ;;
        pacman) run_root pacman -S --needed --noconfirm firefox ;;
        zypper) run_root zypper --non-interactive install MozillaFirefox ;;
        apk) run_root apk add --no-cache firefox ;;
    esac
    has_firefox
}

install_browser() {
    case "$BROWSER_CHOICE" in
        chrome)
            if [[ "$PM" == "apt-get" ]]; then install_chrome_deb || install_chromium; else install_chromium; fi
            ;;
        chromium) install_chromium ;;
        firefox) install_firefox ;;
        auto)
            if has_chrome; then return 0; fi
            if [[ "$PM" == "apt-get" ]]; then
                install_chrome_deb || install_chromium || install_firefox
            else
                install_chromium || install_firefox
            fi
            ;;
    esac
}

echo "Installing base system packages..."
install_base_packages

if [[ "$INSTALL_BROWSER" -eq 1 ]]; then
    if browser_available; then
        echo "A supported browser is already installed."
    else
        echo "No supported browser found; installing one..."
        if ! install_browser || ! browser_available; then
            echo "ERROR: could not install a supported browser automatically." >&2
            echo "Install Google Chrome, Chromium, or Firefox manually, then rerun." >&2
            exit 1
        fi
    fi
else
    echo "Skipping browser installation (--no-browser)."
fi

PYTHON="${PYTHON:-python3}"
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "ERROR: Python 3.10 or newer is required." >&2
    exit 1
fi

if [[ ! -d ".venv" ]]; then
    echo "Creating virtual environment (.venv)..."
    "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --quiet --upgrade pip || true

echo "Installing Python dependencies..."
installed=0
for attempt in 1 2 3 4; do
    if python -m pip install --quiet -r requirements.txt; then
        installed=1
        break
    fi
    delay=$((attempt * 3))
    echo "Dependency install failed (attempt ${attempt}/4); retrying in ${delay}s..." >&2
    sleep "$delay"
done
if [[ "$installed" -ne 1 ]]; then
    echo "ERROR: could not install Python dependencies. Check internet/proxy access." >&2
    exit 1
fi

if [[ ! -f ".env" ]]; then
    cp .env.example .env
    echo "Created .env from .env.example. Add your credentials before running."
fi
chmod 600 .env

cat <<EOF

Setup complete.

Next steps:
  1. Edit .env and set SAMAD_USERNAME / SAMAD_PASSWORD and PUSHMORE_WEBHOOK_URL
     (chmod 600 is applied).
  2. Start the browser version:  ./run.sh
     Start the API version:      ./run.sh api
     Start the scheduler:        ./run.sh scheduler
  3. For Docker, see README.md (docker compose up -d).

Browser preference: ${BROWSER_CHOICE}
Headless mode: on by default (set HEADLESS=0 only for local debugging)
EOF
