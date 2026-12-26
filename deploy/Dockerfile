FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY config ./config
RUN pip install --no-cache-dir .

RUN useradd -m hhagent
USER hhagent

VOLUME ["/home/hhagent/.config/hh-agent", "/home/hhagent/outputs"]
ENTRYPOINT ["hh-agent"]
CMD ["run", "--fixture", "--mode", "dry_run", "--db", "/home/hhagent/outputs/hh_agent.db"]
