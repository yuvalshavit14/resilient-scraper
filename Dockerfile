FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install ".[postgres]"
COPY examples ./examples

RUN useradd --create-home scraper && mkdir /data && chown scraper /data
USER scraper
VOLUME /data

ENTRYPOINT ["resilient-scraper"]
CMD ["run", "examples/books.py", "--out", "/data/books.jsonl", "--state", "/data/state.db"]
