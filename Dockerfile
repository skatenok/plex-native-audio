# syntax=docker/dockerfile:1

# ---- build stage: install packages into a clean prefix -----------------
FROM python:3.12-alpine AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apk add --no-cache --virtual .build-deps \
        build-base \
        libffi-dev \
        yaml-dev

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --no-compile --prefix=/install -r requirements.txt \
    # pycountry ships ~21 MB of gettext translations we never use
    && rm -rf /install/lib/python3.12/site-packages/pycountry/locales \
              /install/lib/python3.12/site-packages/pycountry/tests \
    && find /install -name '__pycache__' -type d -prune -exec rm -rf '{}' +

# ---- runtime stage ----------------------------------------------------
FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apk add --no-cache ca-certificates tzdata su-exec ffmpeg \
    && addgroup -g 1000 app \
    && adduser -D -u 1000 -G app -h /home/app app

COPY --from=builder /install/ /usr/local/

WORKDIR /app
COPY app ./app
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh \
    && mkdir -p /config /media \
    && chown -R app:app /app /config /media

# The entrypoint drops privileges to PUID:PGID (default 1000:1000) after
# fixing /config ownership, so bind mounts created by root also work.
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["daemon"]
