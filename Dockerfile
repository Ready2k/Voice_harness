FROM mirror.gcr.io/library/node:24.22.0-bookworm-slim@sha256:a5f4366e834695d5f363b920c104953a535d3a9864d1bdf74566a0ebe01daee5 AS nova-deps
WORKDIR /probe
COPY scripts/probe/package.json scripts/probe/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund

FROM mirror.gcr.io/library/python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src
WORKDIR /app
COPY requirements.lock ./requirements.lock
# Debian fixes not yet in the pinned base image; drop once a newer digest includes them.
RUN apt-get update && apt-get install -y --no-install-recommends --only-upgrade \
    libpam-modules libpam-modules-bin libpam-runtime libpam0g libzstd1 zlib1g && rm -rf /var/lib/apt/lists/*
# pip is removed once it has installed the lock: nothing needs it at runtime and it vendors its own libraries.
RUN pip install --no-cache-dir --require-hashes -r requirements.lock && pip uninstall -y pip
RUN groupadd --gid 10001 harness && useradd --uid 10001 --gid harness --create-home harness \
    && mkdir -p /data && chown harness:harness /data
COPY --chown=harness:harness src/ ./src/
COPY --chown=harness:harness contracts/ ./contracts/
COPY --chown=harness:harness apps/web/ ./apps/web/
# Caller audio: noise beds for the <scene>_<mild|loud> line profiles and the clip bank for the bank_* voice profiles
# (hash-checked at run time; licences in each folder's ATTRIBUTION.md).
COPY --chown=harness:harness assets/caller/ ./assets/caller/
COPY --chown=harness:harness artifacts/phase2/ ./artifacts/phase2/
COPY --chown=harness:harness artifacts/pricing/ ./artifacts/pricing/
COPY --chown=harness:harness artifacts/phase0/*-capability-report.json ./artifacts/phase0/
# Node runtime for the Nova bridge (same pinned image as nova-deps) + lockfile-installed deps. No credentials.
COPY --from=nova-deps /usr/local/bin/node /usr/local/bin/node
COPY --chown=harness:harness scripts/probe/nova_bridge.mjs scripts/probe/package.json scripts/probe/package-lock.json ./scripts/probe/
COPY --from=nova-deps --chown=harness:harness /probe/node_modules ./scripts/probe/node_modules
USER harness

FROM base AS test
COPY --chown=harness:harness tests/ ./tests/
COPY --chown=harness:harness scripts/voice_conversation.py ./scripts/voice_conversation.py
COPY --chown=harness:harness scripts/rescore_bakeoff_report.py ./scripts/rescore_bakeoff_report.py
COPY --chown=harness:harness scripts/voice_naturalness.py ./scripts/voice_naturalness.py
COPY --chown=harness:harness scripts/compare_prompt_profiles.py ./scripts/compare_prompt_profiles.py
COPY --chown=harness:harness scripts/build_regional_context.py ./scripts/build_regional_context.py
COPY --chown=harness:harness scripts/build_conversation_assessment.py ./scripts/build_conversation_assessment.py
COPY --chown=harness:harness scenarios/ ./scenarios/
COPY --chown=harness:harness artifacts/regional-caller-2026-11-01/ ./artifacts/regional-caller-2026-11-01/
COPY --chown=harness:harness artifacts/voice-conversation-v2/plan.json artifacts/voice-conversation-v2/results.json ./artifacts/voice-conversation-v2/
COPY --chown=harness:harness artifacts/voice-conversation-v2/assessment/assessments.psv ./artifacts/voice-conversation-v2/assessment/
ENV HARNESS_REQUIRE_NOVA_RUNTIME=1
COPY --chown=harness:harness artifacts/phase0/ ./artifacts/phase0/
CMD ["python", "-m", "unittest", "discover", "-s", "tests", "-v"]

FROM mirror.gcr.io/library/node:24.22.0-bookworm-slim@sha256:a5f4366e834695d5f363b920c104953a535d3a9864d1bdf74566a0ebe01daee5 AS browser-test
WORKDIR /app
COPY apps/web/ ./apps/web/
COPY tests/browser/ ./tests/browser/
COPY contracts/approval-fixture.json ./contracts/approval-fixture.json
USER node
CMD ["node", "--test", "tests/browser/scheduler.test.mjs", "tests/browser/coverage.test.mjs", "tests/browser/clock-sync.test.mjs", "tests/browser/runs.test.mjs", "tests/browser/onboarding.test.mjs", "tests/browser/interactive-caller.test.mjs"]

FROM base AS runtime
ENTRYPOINT ["python", "-m", "voice_harness"]
CMD ["golden-run", "--output", "/data/golden-run.json"]
