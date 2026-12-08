# Headless container image for the Selenium version.
# The application writes no logs and no debug artifacts; Telegram is the only
# reporting channel. The only writable volume is /data (state and run lock).
#
# On networks where Docker Hub is blocked, override the base image, e.g.:
#   SAMAD_BASE_IMAGE=registry.docker.ir/library/python:3.11-slim-bookworm docker compose build
ARG BASE_IMAGE=python:3.11-slim-bookworm
FROM ${BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LANG=C.UTF-8 \
    TZ=Asia/Tehran \
    HEADLESS=1 \
    SAMAD_NO_SANDBOX=1 \
    SAMAD_SKIP_SELENIUM_MANAGER=1 \
    SAMAD_STATE_DIR=/data

# Debian's Chromium and chromedriver are always the same version, so the bot
# works without downloading a driver. tini reaps Chrome processes; gosu drops
# privileges after fixing volume ownership.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        chromium \
        chromium-driver \
        ca-certificates \
        tzdata \
        fonts-noto-core \
        tini \
        gosu \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /app /data \
    && chown -R app:app /app /data /home/app

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Only production browser files are copied. Tests, mocks, development
# dependencies, logs, and local state never enter the image.
COPY bot.py browser_setup.py main.py scheduler_main.py ./
COPY samad_common ./samad_common
COPY docker-entrypoint.sh ./
RUN chmod +x docker-entrypoint.sh \
    && chown -R app:app /app

VOLUME ["/data"]

ENTRYPOINT ["tini", "--", "/app/docker-entrypoint.sh"]
CMD ["python", "main.py"]
