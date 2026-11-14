# Base on the official Playwright image (all browser system-deps preinstalled,
# Ubuntu noble). Patchright ships its own patched Chromium which we fetch with
# `patchright install chromium` (no --with-deps, so no apt font-package mismatch).
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

# Headful browser runs under Xvfb; x11vnc + noVNC mirror it for the CAPTCHA relay.
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify procps curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
# --ignore-installed: the base image has distro-managed packages (typing_extensions)
# without RECORD files that pip can't uninstall; install ours fresh over them.
RUN pip install --no-cache-dir --ignore-installed -r requirements.txt
RUN patchright install chromium

COPY app ./app
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 9100 6080
CMD ["/entrypoint.sh"]
