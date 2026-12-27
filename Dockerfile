# The digest is a multi-platform index: linux/amd64 and linux/arm64 use the same source.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

# CI checkouts belong to another user, so Git must accept any owner here.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system safe.directory '*' \
    && useradd --uid 10001 --create-home dpm

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY ci/build-constraints.txt ci/runtime-constraints.txt ./ci/
COPY src ./src
RUN python -m pip install --no-cache-dir -r ci/build-constraints.txt \
    && python -m pip install --no-cache-dir --no-build-isolation -c ci/runtime-constraints.txt . \
    && rm -rf build src

USER dpm
WORKDIR /work
CMD ["dpm", "--help"]
