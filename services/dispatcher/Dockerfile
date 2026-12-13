# Build from repository root; the dispatcher uses the current standalone packages.
FROM python:3.12.12-slim AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home doubleagent
COPY sdk/python /sdk
COPY services/github /app/services/github
COPY services/islo /app/services/islo
COPY services/linear /app/services/linear
COPY services/dispatcher /app/services/dispatcher
RUN pip install --no-cache-dir /sdk /app/services/github /app/services/islo /app/services/linear /app/services/dispatcher \
    && python -m doubleagent.github.fixtures /opt/fixture
WORKDIR /app/services/dispatcher
USER doubleagent
EXPOSE 8080
ENTRYPOINT ["python", "server/main.py"]
CMD ["--git-root", "/opt/fixture/git", "--object-root", "/opt/fixture/objects"]

FROM runtime AS tests
USER root
RUN apt-get update && apt-get install -y --no-install-recommends curl openssl \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest==8.4.2 ruff==0.12.12 \
    && sh /app/services/github/scripts/install_gh.sh /opt/tools > /opt/gh-path \
    && ln -s "$(cat /opt/gh-path)" /usr/local/bin/gh-test
ENV DA_GH=/usr/local/bin/gh-test
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["-q"]
