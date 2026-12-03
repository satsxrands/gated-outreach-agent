# A generic image for the weekly job. Scraping is requests-based (no headless browser),
# so a slim base is enough. Pass commands as arguments, for example:
#   docker run --env-file .env IMAGE run
#   docker run --env-file .env IMAGE resume latest
FROM python:3.12-slim

WORKDIR /app

# Install dependencies first for layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code. Secrets and databases are excluded by .dockerignore and come from the environment.
COPY gated_outreach ./gated_outreach
COPY data ./data

# Run as an unprivileged user; it only needs to write its database and run state.
RUN useradd --create-home --uid 10001 outreach && chown -R outreach /app
USER outreach

ENTRYPOINT ["python", "-m", "gated_outreach"]
CMD ["status"]
