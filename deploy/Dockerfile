FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY config ./config
COPY data/fixtures ./data/fixtures
RUN pip install --no-cache-dir --no-deps .

RUN useradd -m hhagent \
    && mkdir -p /home/hhagent/.config/hh-agent /home/hhagent/outputs /home/hhagent/data/private \
    && chown -R hhagent:hhagent /home/hhagent

USER hhagent
EXPOSE 8787

VOLUME ["/home/hhagent/.config/hh-agent", "/home/hhagent/outputs"]
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=3).read()"

ENTRYPOINT ["hh-agent"]
CMD ["run", "--fixture", "--mode", "dry_run", "--db", "/home/hhagent/outputs/hh_agent.db"]
