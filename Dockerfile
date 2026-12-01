FROM python:3.12-bookworm@sha256:5f0cc9bc924d72614831d2b1575de5d7c4114609a0d42ca60dfc2f0abca10dd6

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY ci/build-constraints.txt ci/runtime-constraints.txt ./ci/
COPY src ./src

# The base image supplies Git for all snapshot and publication commands.
RUN git --version \
    && python -m pip install --no-cache-dir -r ci/build-constraints.txt \
    && python -m pip install --no-cache-dir --no-build-isolation -c ci/runtime-constraints.txt .
