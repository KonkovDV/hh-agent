FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/hh_agent ./src/hh_agent
COPY config/config.example.toml config/policy.example.json ./config/
COPY data/fixtures ./data/fixtures
RUN pip install --no-cache-dir --no-deps .

RUN useradd -m hhagent \
    && mkdir -p /home/hhagent/.config/hh-agent /home/hhagent/outputs /home/hhagent/data/private /home/hhagent/backups \
    && chown -R hhagent:hhagent /home/hhagent

USER hhagent
RUN python -I -B -c "from hh_agent.application.skill_graph import EscoOntology; EscoOntology.load_default()"
EXPOSE 8787

VOLUME ["/home/hhagent/.config/hh-agent", "/home/hhagent/outputs"]
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=3).read()"

ENTRYPOINT ["hh-agent"]
CMD ["run", "--fixture", "--mode", "dry_run", "--db", "/home/hhagent/outputs/hh_agent.db", "--review-dir", "/home/hhagent/outputs/review_queue", "--lock-file", "/home/hhagent/outputs/.hh-agent.lock"]
