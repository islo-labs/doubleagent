# Build from the repository root: docker build -f services/github/Dockerfile .
FROM python:3.12.12-slim AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home doubleagent
COPY sdk/python /sdk
COPY services/github /app
WORKDIR /app
RUN pip install --no-cache-dir /sdk . \
    && python -m doubleagent.github.fixtures /opt/fixture
USER doubleagent
EXPOSE 8080
ENTRYPOINT ["python", "server/main.py"]
CMD ["--git-root", "/opt/fixture/git", "--object-root", "/opt/fixture/objects"]

FROM runtime AS tests
USER root
RUN apt-get update && apt-get install -y --no-install-recommends curl openssl \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest==8.4.2 ruff==0.12.12 \
    && sh scripts/install_gh.sh /opt/tools > /opt/gh-path \
    && ln -s "$(cat /opt/gh-path)" /usr/local/bin/gh-test
ENV DA_GH=/usr/local/bin/gh-test
ENV GH_TEST_BIN=/usr/local/bin/gh-test
ENTRYPOINT ["python", "-m", "pytest"]
CMD ["-q"]
