# Execution environment for three-loop jobs (the `docker` backend of llmstack.tools.three_loop_batch).
#
# TEMPLATE reconstructed from the image the Spark validation ran in (python 3.12 on Debian bookworm, Node 22, Chromium + Playwright,
# Claude Code 2.1.332, user uid 501). It has not been rebuilt from this file; check it against your machine before relying on it.
# Build and start with:   bin/three_loop_batch.bash docker BATCH.json --apply build ; ... --apply run
#
# The container only runs the coding session (gateway, Claude CLI) and the project's verifier. oMLX stays on the host and is reached
# through the host relay (host.docker.internal:8766). Optional Headroom lives in a venv under /work/headroom-runtime (see the guide).
FROM python:3.12-slim-bookworm

ARG UID=501
ARG GID=20
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 LANG=C.UTF-8 \
    PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium NODE_PATH=/work/tools/node_modules HOME=/work/home \
    GIT_AUTHOR_NAME="Kowalski Experiment" GIT_AUTHOR_EMAIL=kowalski@localhost \
    GIT_COMMITTER_NAME="Kowalski Experiment" GIT_COMMITTER_EMAIL=kowalski@localhost

# libatomic1: Node; chromium: browser verifiers (drop it for projects whose tests do not need a browser).
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates git libatomic1 chromium fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

# Node 22 (Claude Code needs it) copied from the official image.
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-bookworm-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# llmstack runtime (rich, psutil) and the tools the verifiers use.
RUN pip install --no-cache-dir "rich>=13,<15" "psutil>=5.9,<8" "pytest>=8,<10" playwright

# The coding client. Pin the version you validated.
RUN npm install -g @anthropic-ai/claude-code@2.1.332

RUN useradd --uid ${UID} --gid ${GID} --no-create-home --home-dir /work/home experiment
USER experiment
WORKDIR /opt/controller
CMD ["sleep", "infinity"]
