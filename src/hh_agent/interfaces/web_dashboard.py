"""Локальный Web Control Center для hh-agent v1.0.0 (чистый Python 3.12+ stdlib).

Объединяет в одном процессе и одной SQLite WAL БД:
- защищённый UI (5 вкладок: Review Queue, Kanban & Funnel, Live Ingest, 8-Reader Twin & ATS, Profile & System);
- строгий CSP без inline `<script>`, CSRF-токен `X-HH-Agent-CSRF`, проверка `Origin` и fail-closed Bearer для не-loopback;
- опционально совмещённый MCP-сервер (`POST/DELETE /mcp`, `GET /.well-known/agent.json`) для внешних ИИ-агентов.
"""

from __future__ import annotations

import argparse
import dataclasses
import hmac
import html
import json
import os
import secrets
import sys
import threading
import webbrowser
from collections.abc import Sequence
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final
from urllib.parse import unquote, urlsplit

from hh_agent import __version__
from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.chat_copilot import EmployerChatCoPilot
from hh_agent.application.claim_verifier import ClaimVerifier, OutputLeakGuard
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.employer_osint import EmployerOSINTEngine
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.interview_prep import InterviewPrepEngine
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.precision_strategy import FunnelDiagnosticsEngine
from hh_agent.application.radar_tools import (
    KanbanTrackerEngine,
    TelegramVacancyParser,
    VacancyRedFlagDetector,
)
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    CandidateProfile,
    ChatQuestion,
    SearchQuerySpec,
    utc_now,
)
from hh_agent.domain.state_machine import ApplicationStateMachine
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy
from hh_agent.infrastructure.runtime_config import (
    build_llm_provider,
    load_dotenv_file,
    load_runtime_settings,
)
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.safety import (
    BatchLimiter,
    ChallengeCooldown,
    CircuitBreaker,
    MandateAuthority,
    PacingController,
    PacingProfile,
    RollingDailyLimiter,
    WorkWindow,
)

from .mcp_http import is_loopback_host, is_origin_allowed
from .mcp_server import DEFAULT_MCP_PROTOCOL_VERSION, MCPToolRegistry
from .protocol_2027 import build_a2a_agent_card

_MAX_BODY_BYTES: Final = 8 * 1024 * 1024
_CSP_HEADER: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'"
)
_ALLOWED_OUTCOMES: Final[frozenset[str]] = frozenset(
    {"VIEWED", "CHAT_AI_FOLLOWUP", "INVITED", "REJECTED", "WITHDRAWN"}
)

_DASHBOARD_CSS: Final = """:root{
--bg:#f4f7fb;--surface:#fff;--alt:#eef3f8;--ink:#0f172a;--muted:#475569;
--border:#cbd5e1;--accent:#0f4c81;--pass:#166534;--pass-bg:#dcfce7;
--warn:#854d0e;--warn-bg:#fef9c3;--fail:#991b1b;--fail-bg:#fee2e2;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
--sans:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
}
[data-theme="dark"]{
--bg:#0b1120;--surface:#11192c;--alt:#18233c;--ink:#e2e8f0;--muted:#94a3b8;
--border:#263554;--accent:#60a5fa;--pass:#86efac;--pass-bg:rgba(22,101,52,.35);
--warn:#fde047;--warn-bg:rgba(133,77,14,.35);--fail:#fca5a5;--fail-bg:rgba(153,27,27,.35);
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);font-size:14px;line-height:1.5}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 20px;background:var(--surface);border-bottom:1px solid var(--border);position:sticky;top:0;z-index:10;flex-wrap:wrap}
.brand{font-weight:800;font-size:16px}
.tabs{display:flex;gap:6px;flex-wrap:wrap}
button,.btn{font:inherit;cursor:pointer;border:1px solid var(--border);background:var(--surface);color:var(--ink);border-radius:7px;padding:6px 11px;font-weight:600;text-decoration:none;display:inline-flex;align-items:center;gap:4px}
button.primary,.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
[data-theme="dark"] button.primary{color:#0b1120}
button.tab.active{background:var(--accent);border-color:var(--accent);color:#fff}
[data-theme="dark"] button.tab.active{color:#0b1120}
main{max-width:1180px;margin:0 auto;padding:18px 20px}
.panel{display:none}.panel.active{display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:12px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin-bottom:14px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:14px}
.kpi-val{font-family:var(--mono);font-size:22px;font-weight:800;color:var(--accent)}
.kpi-lbl{font-size:12px;color:var(--muted)}
.meta{font-size:12px;color:var(--muted);font-family:var(--mono)}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:8px}
textarea,input,select{width:100%;padding:8px 10px;border:1px solid var(--border);border-radius:7px;background:var(--alt);color:var(--ink);font-family:var(--sans);margin-top:4px}
textarea{min-height:110px;font-family:var(--mono);font-size:12px}
pre{background:var(--alt);border:1px solid var(--border);border-radius:8px;padding:10px;overflow:auto;font-family:var(--mono);font-size:12px;white-space:pre-wrap;max-height:360px}
.chip{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;font-family:var(--mono)}
.ok{background:var(--pass-bg);color:var(--pass)}.warn{background:var(--warn-bg);color:var(--warn)}.err{background:var(--fail-bg);color:var(--fail)}
.status-bar{padding:8px 12px;border-radius:8px;background:var(--alt);border:1px solid var(--border);margin-bottom:12px;font-size:13px}
.hidden{display:none}
label{display:block;font-weight:600;margin-top:8px;font-size:12px;color:var(--muted)}
h2{margin:0 0 10px;font-size:18px}
h3{margin:0 0 6px;font-size:15px}
.kanban{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}
.col{background:var(--alt);border:1px solid var(--border);border-radius:9px;padding:10px}
.col-item{background:var(--surface);border:1px solid var(--border);border-radius:7px;padding:8px;margin-top:6px;font-size:12px}
"""

_DASHBOARD_JS: Final = """(() => {
  "use strict";
  const csrfMeta = document.querySelector('meta[name="hh-csrf"]');
  const CSRF = csrfMeta ? csrfMeta.content : "";
  let currentState = null;

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };

  function setStatus(msg, isErr) {
    const bar = document.getElementById("status-bar");
    bar.textContent = msg;
    bar.className = "status-bar " + (isErr ? "err" : "ok");
  }

  async function apiGet(path) {
    const res = await fetch(path, { headers: { Accept: "application/json" } });
    if (!res.ok) throw new Error(await res.text());
    return res.json();
  }

  async function apiPost(path, body) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-HH-Agent-CSRF": CSRF },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || JSON.stringify(data));
    return data;
  }

  function renderQueue(state) {
    const box = document.getElementById("queue-list");
    box.textContent = "";
    const items = state.review_items || [];
    if (!items.length) {
      box.appendChild(el("div", "card", "Очередь ревью пуста. Загрузите вакансии во вкладке Live Ingest."));
      return;
    }
    items.forEach((it) => {
      const card = el("div", "card");
      card.appendChild(el("h3", "", it.vacancy_id + " — " + (it.title || it.employer_id)));
      card.appendChild(el("div", "meta", it.state + " · slot=" + (it.resume_id || "-") + " · T1=" + (it.tier1_score ?? "-") + " · Judge=" + (it.judge_score ?? "-")));
      if (it.pause_reason) card.appendChild(el("div", "chip warn", it.pause_reason));
      if (it.cover_letter) {
        const pre = el("pre", "", it.cover_letter);
        card.appendChild(pre);
      }
      const row = el("div", "row");
      if (it.state === "AWAITING_APPROVAL") {
        const bOk = el("button", "primary", "Одобрить (HITL)");
        bOk.addEventListener("click", async () => {
          try {
            const r = await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/approve", {});
            setStatus("Одобрено: " + r.vacancy_id + " -> " + r.state, false);
            await refresh();
          } catch (e) { setStatus("Ошибка одобрения: " + e.message, true); }
        });
        row.appendChild(bOk);
      }
      const bTwin = el("button", "", "8-Reader Twin + ATS");
      bTwin.addEventListener("click", () => runTwin(it.vacancy_id));
      row.appendChild(bTwin);
      const bHtml = el("a", "btn", "ATS HTML");
      bHtml.href = "/api/resume-html/" + encodeURIComponent(it.vacancy_id);
      bHtml.target = "_blank";
      row.appendChild(bHtml);
      const bRej = el("button", "", "Отклонить");
      bRej.addEventListener("click", async () => {
        try {
          await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/outcome", { outcome: "WITHDRAWN" });
          setStatus("Переведено в WITHDRAWN: " + it.vacancy_id, false);
          await refresh();
        } catch (e) { setStatus("Ошибка: " + e.message, true); }
      });
      row.appendChild(bRej);
      card.appendChild(row);
      box.appendChild(card);
    });
  }

  function renderKanban(state) {
    const kpis = document.getElementById("funnel-kpis");
    kpis.textContent = "";
    const byState = (state.funnel && state.funnel.by_state) || {};
    [
      ["Всего карточек", state.kanban.total_cards],
      ["На ревью", (state.kanban.columns.TO_REVIEW || []).length],
      ["Отправлено", byState.SUBMITTED || 0],
      ["Приглашений", byState.INVITED || 0],
      ["Цепочка аудита", state.integrity.audit_chain_ok ? "OK" : "ERR"],
      ["Согласованность", state.integrity.state_event_consistency_ok ? "OK" : "ERR"],
    ].forEach(([lbl, val]) => {
      const box = el("div", "card");
      box.appendChild(el("div", "kpi-val", val));
      box.appendChild(el("div", "kpi-lbl", lbl));
      kpis.appendChild(box);
    });

    const board = document.getElementById("kanban-board");
    board.textContent = "";
    Object.entries(state.kanban.columns || {}).forEach(([col, cards]) => {
      const c = el("div", "col");
      c.appendChild(el("h3", "", col + " (" + cards.length + ")"));
      cards.forEach((cd) => {
        const item = el("div", "col-item");
        item.appendChild(el("strong", "", cd.vacancy_id));
        item.appendChild(el("div", "meta", cd.state + " · J=" + (cd.judge_score ?? "-")));
        c.appendChild(item);
      });
      board.appendChild(c);
    });
  }

  function renderProfile(state) {
    const box = document.getElementById("profile-view");
    box.textContent = "";
    const info = el("div", "card");
    info.appendChild(el("h3", "", "Сводка системы (v" + state.version + ")"));
    info.appendChild(el("pre", "", JSON.stringify({
      db_path: state.db_path,
      mcp_enabled: state.mcp_enabled,
      integrity: state.integrity,
      slots: state.slots,
      diagnostics: state.diagnostics,
    }, null, 2)));
    box.appendChild(info);

    const fCard = el("div", "card");
    fCard.appendChild(el("h3", "", "Аудит Единого профиля (" + state.profile_findings.length + ")"));
    state.profile_findings.forEach((f) => {
      const row = el("div", "col-item");
      row.appendChild(el("span", "chip " + (f.severity === "critical" ? "err" : "warn"), f.code));
      row.appendChild(el("div", "", f.message));
      fCard.appendChild(row);
    });
    box.appendChild(fCard);
  }

  async function runTwin(vid) {
    switchTab("twin");
    document.getElementById("twin-vac-id").value = vid;
    try {
      const res = await apiPost("/api/analyze/twin", { vacancy_id: vid });
      document.getElementById("twin-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Twin + ATS + Prep готовы для " + vid, false);
    } catch (e) {
      setStatus("Ошибка анализа: " + e.message, true);
    }
  }

  async function refresh() {
    try {
      currentState = await apiGet("/api/state");
      renderQueue(currentState);
      renderKanban(currentState);
      renderProfile(currentState);
    } catch (e) {
      setStatus("Ошибка загрузки состояния: " + e.message, true);
    }
  }

  function switchTab(id) {
    document.querySelectorAll("button.tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === id));
    document.querySelectorAll("section.panel").forEach((p) => p.classList.toggle("active", p.id === "panel-" + id));
  }

  document.querySelectorAll("button.tab").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });

  document.getElementById("theme-btn").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", cur);
  });

  document.getElementById("refresh-btn").addEventListener("click", refresh);

  document.getElementById("btn-hh-live").addEventListener("click", async () => {
    const query = document.getElementById("hh-query").value;
    const area = document.getElementById("hh-area").value;
    const perPage = Number(document.getElementById("hh-per-page").value || 5);
    const hydrate = Number(document.getElementById("hh-hydrate").value || 3);
    setStatus("Загрузка живых вакансий из api.hh.ru...", false);
    try {
      const res = await apiPost("/api/ingest/hh-live", { query, area, per_page: perPage, hydrate_limit: hydrate });
      document.getElementById("ingest-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Обработано вакансий: " + res.count, false);
      await refresh();
    } catch (e) {
      setStatus("Ошибка live sync: " + e.message, true);
    }
  });

  document.getElementById("btn-tg-ingest").addEventListener("click", async () => {
    const raw_text = document.getElementById("tg-text").value;
    const channel = document.getElementById("tg-channel").value;
    try {
      const res = await apiPost("/api/ingest/telegram", { raw_text, channel });
      document.getElementById("ingest-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Пост обработан: " + res.vacancy_id + " -> " + res.state, false);
      await refresh();
    } catch (e) {
      setStatus("Ошибка разбора: " + e.message, true);
    }
  });

  document.getElementById("btn-run-twin").addEventListener("click", () => {
    const vid = document.getElementById("twin-vac-id").value.trim();
    if (vid) runTwin(vid);
  });

  document.getElementById("btn-chat-draft").addEventListener("click", async () => {
    const vacancy_id = document.getElementById("chat-vac-id").value.trim() || "vac_chat";
    const question = document.getElementById("chat-q").value.trim();
    if (!question) return;
    try {
      const res = await apiPost("/api/chat-draft", { vacancy_id, question });
      document.getElementById("twin-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Черновик ответа для чата готов", false);
    } catch (e) {
      setStatus("Ошибка chat-draft: " + e.message, true);
    }
  });

  refresh();
})();
"""


def _render_dashboard_html(csrf_token: str, *, mcp_enabled: bool) -> str:
    esc_csrf = html.escape(csrf_token, quote=True)
    mcp_note = "MCP: /mcp active" if mcp_enabled else "MCP: disabled"
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta name="hh-csrf" content="{esc_csrf}">'
        f"<title>hh-agent v{__version__} — Control Center</title>"
        '<link rel="stylesheet" href="/styles.css"></head><body>'
        "<header>"
        f'<div class="brand">hh-agent v{__version__} <span class="chip ok">{mcp_note}</span></div>'
        '<nav class="tabs">'
        '<button type="button" class="tab active" data-tab="queue">Review Queue</button>'
        '<button type="button" class="tab" data-tab="kanban">Kanban &amp; Funnel</button>'
        '<button type="button" class="tab" data-tab="ingest">Live Ingest</button>'
        '<button type="button" class="tab" data-tab="twin">8-Reader Twin &amp; ATS</button>'
        '<button type="button" class="tab" data-tab="profile">Profile &amp; System</button>'
        "</nav>"
        '<div class="row"><button type="button" id="refresh-btn">Обновить</button>'
        '<button type="button" id="theme-btn">Тема</button></div>'
        "</header>"
        '<main><div id="status-bar" class="status-bar">Готов к работе (HITL, Zero-Fabrication, OFF == ON).</div>'
        '<section id="panel-queue" class="panel active"><h2>Очередь HITL-ревью</h2><div id="queue-list" class="grid"></div></section>'
        '<section id="panel-kanban" class="panel"><h2>Воронка и канбан</h2><div id="funnel-kpis" class="kpis"></div><div id="kanban-board" class="kanban"></div></section>'
        '<section id="panel-ingest" class="panel"><h2>Live Ingest</h2><div class="grid">'
        '<div class="card"><h3>Публичный поиск api.hh.ru</h3>'
        '<label for="hh-query">Запрос</label><input id="hh-query" value="Python FastAPI">'
        '<label for="hh-area">area ID (1=Москва, 2=СПб)</label><input id="hh-area" value="1">'
        '<label for="hh-per-page">Вакансий за запрос</label><input id="hh-per-page" type="number" min="1" max="50" value="5">'
        '<label for="hh-hydrate">Догрузить полных карточек</label><input id="hh-hydrate" type="number" min="0" max="20" value="3">'
        '<div class="row"><button type="button" class="primary" id="btn-hh-live">Загрузить из api.hh.ru</button></div></div>'
        '<div class="card"><h3>Вставка поста из Telegram</h3>'
        '<label for="tg-channel">Канал</label><input id="tg-channel" value="@python_jobs_ru">'
        '<label for="tg-text">Текст вакансии</label><textarea id="tg-text" placeholder="Вставьте текст вакансии..."></textarea>'
        '<div class="row"><button type="button" class="primary" id="btn-tg-ingest">Разобрать и оценить</button></div></div>'
        '</div><pre id="ingest-out"></pre></section>'
        '<section id="panel-twin" class="panel"><h2>8-Reader Digital Twin, ATS и Chat Co-Pilot</h2><div class="grid">'
        '<div class="card"><h3>Анализ сохранённой вакансии</h3>'
        '<label for="twin-vac-id">vacancy_id</label><input id="twin-vac-id" placeholder="id из очереди или ingest">'
        '<div class="row"><button type="button" class="primary" id="btn-run-twin">Запустить Twin + ATS + Prep</button></div></div>'
        '<div class="card"><h3>Ответ для ИИ-чата работодателя</h3>'
        '<label for="chat-vac-id">vacancy_id</label><input id="chat-vac-id" value="vac_chat">'
        '<label for="chat-q">Вопрос</label><input id="chat-q" placeholder="Расскажите про опыт с Docker и Python?">'
        '<div class="row"><button type="button" class="primary" id="btn-chat-draft">Подготовить черновик</button></div></div>'
        '</div><pre id="twin-out"></pre></section>'
        '<section id="panel-profile" class="panel"><h2>Профиль и диагностика</h2><div id="profile-view" class="grid"></div></section>'
        '</main><script src="/app.js"></script></body></html>'
    )


class _DashboardRuntime:
    def __init__(
        self,
        *,
        policy: ApplicationPolicy,
        profile: CandidateProfile,
        db_path: str | Path,
        review_dir: str | Path,
        policy_path: str | Path | None = None,
        enable_mcp: bool = False,
        llm_mode: str = "auto",
        hh_client: OfficialHHApiClient | None = None,
    ) -> None:
        self.policy = policy
        self.profile = profile
        self.db_path = str(db_path)
        self.review_dir = Path(review_dir)
        self.review_dir.mkdir(parents=True, exist_ok=True)
        self.policy_path = policy_path
        self.settings = load_runtime_settings(policy_path)
        self.enable_mcp = enable_mcp
        self.llm_mode = llm_mode
        self.lock = threading.RLock()
        self.mandate_authority = MandateAuthority(secrets.token_bytes(32))
        self.hh_client = hh_client or OfficialHHApiClient(
            access_token=self.settings.hh_access_token,
            hh_user_agent=self.settings.hh_user_agent,
        )
        self.mcp_registry = MCPToolRegistry(policy=policy, profile=profile, db_path=self.db_path)
        self.csrf_token = secrets.token_hex(24)

    def _build_pipeline(self, repo: SQLiteStateRepository) -> ApplicationPipeline:
        llm = build_llm_provider(self.policy, self.settings, cache_repo=repo, provider_mode=self.llm_mode)
        linter = AntiSlopLinter(self.policy)
        cooldown = ChallengeCooldown()
        pacer = PacingController(
            PacingProfile(
                base_delay=self.policy.pacing_base_delay,
                long_pause_chance=self.policy.pacing_long_pause_chance,
                long_pause=self.policy.pacing_long_pause,
                micro_rest_every=self.policy.pacing_micro_rest_every,
                micro_rest=self.policy.pacing_micro_rest,
                rest_after_applies=self.policy.pacing_rest_after_applies,
                rest_seconds=self.policy.pacing_rest_seconds,
            ),
            cooldown=cooldown,
        )
        initial = repo.counted_timestamps_since(utc_now() - timedelta(days=1))
        return ApplicationPipeline(
            policy=self.policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(self.review_dir),
            tier0_filter=Tier0Filter(self.policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(self.policy.dilution_penalty_weight),
            judge=MirrorHHJudge(llm, self.policy),
            cover_letter_gen=CoverLetterGenerator(llm, linter),
            circuit_breaker=CircuitBreaker(
                failure_threshold=self.policy.breaker_failure_threshold,
                reset_after_sec=self.policy.breaker_reset_after_sec,
            ),
            challenge_cooldown=cooldown,
            daily_limiter=RollingDailyLimiter(self.policy.max_daily_applications, initial=initial),
            batch_limiter=BatchLimiter(self.policy.batch_size),
            work_window=WorkWindow(self.policy.work_window_start_hour, self.policy.work_window_end_hour),
            pacer=pacer,
            osint_engine=EmployerOSINTEngine(),
            bandit_router=ThompsonSamplingRouter(),
            mandate_authority=self.mandate_authority,
            enable_notary_gate=True,
        )

    def get_state(self) -> dict[str, Any]:
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            records = repo.list_applications()
            funnel = repo.get_funnel_stats()
            chain_ok, chain_detail, _ = repo.verify_audit_chain()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            merkle_root, tree_size = repo.get_audit_merkle_root()
            review_items: list[dict[str, Any]] = []
            for rec in records:
                if rec.state in {ApplicationState.AWAITING_APPROVAL, ApplicationState.PAUSED_HUMAN_ACTION}:
                    vac = repo.get_vacancy(rec.vacancy_id)
                    review_items.append(
                        {
                            "vacancy_id": rec.vacancy_id,
                            "employer_id": rec.employer_id,
                            "title": vac.title if vac else None,
                            "hh_url": vac.hh_url if vac else None,
                            "state": rec.state.value,
                            "resume_id": rec.resume_id,
                            "tier1_score": rec.tier1_score,
                            "judge_score": rec.judge_score,
                            "cover_letter": rec.cover_letter,
                            "pause_reason": rec.pause_reason,
                        }
                    )
        kanban_board = KanbanTrackerEngine().build_board(records)
        sched = ResumeFreshnessScheduler()
        findings = UnifiedProfileAuditor(sched).audit(self.profile)
        diagnostics = FunnelDiagnosticsEngine().diagnose(funnel.get("by_state", {}))
        return {
            "version": __version__,
            "db_path": self.db_path,
            "mcp_enabled": self.enable_mcp,
            "funnel": funnel,
            "kanban": {
                "total_cards": kanban_board.total_cards,
                "columns": {k: [dataclasses.asdict(c) for c in v] for k, v in kanban_board.columns.items()},
                "reminders": [dataclasses.asdict(r) for r in kanban_board.reminders],
            },
            "review_items": review_items,
            "slots": [
                {
                    "resume_id": s.resume_id,
                    "title": s.title,
                    "visible_to_all": s.visible_to_all,
                    "age_days": round(sched.age_days(s), 1),
                    "next_bump_utc": sched.next_bump_time(s).isoformat(),
                }
                for s in self.profile.resume_slots
            ],
            "profile_findings": [dataclasses.asdict(f) for f in findings],
            "diagnostics": [dataclasses.asdict(d) for d in diagnostics],
            "integrity": {
                "audit_chain_ok": chain_ok,
                "audit_events": chain_detail if chain_ok else None,
                "state_event_consistency_ok": cons_ok,
                "mismatches": mismatches,
                "merkle_root_sha256": merkle_root,
                "merkle_tree_size": tree_size,
            },
        }


def _make_handler(
    runtime: _DashboardRuntime,
    *,
    auth_token: str | None,
    allowed_origins: tuple[str, ...],
    mcp_sessions: set[str],
) -> type[BaseHTTPRequestHandler]:
    class _WebHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[hh-agent-web] {self.address_string()} {format % args}\n")

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, raw, "application/json; charset=utf-8", extra_headers)

        def _check_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None or is_origin_allowed(origin, allowed_origins):
                return True
            self._send_json(403, {"error": f"Origin not allowed: {origin}"})
            return False

        def _check_auth(self) -> bool:
            if not auth_token:
                return True
            header = self.headers.get("Authorization") or ""
            if hmac.compare_digest(header, f"Bearer {auth_token}"):
                return True
            self._send_json(401, {"error": "Unauthorized"}, {"WWW-Authenticate": "Bearer"})
            return False

        def _check_csrf(self) -> bool:
            token = self.headers.get("X-HH-Agent-CSRF") or ""
            if hmac.compare_digest(token, runtime.csrf_token):
                return True
            self._send_json(403, {"error": "Invalid or missing X-HH-Agent-CSRF header"})
            return False

        def _read_json_body(self) -> dict[str, Any] | None:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(400, {"error": "Missing Content-Length"})
                return None
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length < 0:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length > _MAX_BODY_BYTES:
                self._send_json(413, {"error": "Payload too large"})
                return None
            try:
                parsed = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return None
            if not isinstance(parsed, dict):
                self._send_json(400, {"error": "JSON body must be an object"})
                return None
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "server": "hh-agent-web",
                        "version": __version__,
                        "db_path": runtime.db_path,
                        "mcp_enabled": runtime.enable_mcp,
                        "read_only_mcp": True,
                    },
                )
                return
            if path == "/":
                page = _render_dashboard_html(runtime.csrf_token, mcp_enabled=runtime.enable_mcp)
                self._send_bytes(
                    200,
                    page.encode("utf-8"),
                    "text/html; charset=utf-8",
                    {"Content-Security-Policy": _CSP_HEADER},
                )
                return
            if path == "/styles.css":
                self._send_bytes(200, _DASHBOARD_CSS.encode("utf-8"), "text/css; charset=utf-8")
                return
            if path == "/app.js":
                self._send_bytes(200, _DASHBOARD_JS.encode("utf-8"), "application/javascript; charset=utf-8")
                return
            if path == "/.well-known/agent.json" and runtime.enable_mcp:
                if not self._check_origin():
                    return
                self._send_json(200, build_a2a_agent_card(runtime.profile, runtime.policy))
                return
            if path == "/api/state":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.get_state())
                return
            if path.startswith("/api/resume-html/"):
                if not self._check_origin() or not self._check_auth():
                    return
                vid = unquote(path[len("/api/resume-html/") :]).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                if vac is None:
                    self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                    return
                pkg = ZeroFabricationResumeAdapter().adapt(vac, runtime.profile)
                self._send_bytes(
                    200,
                    pkg.single_column_html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'"},
                )
                return
            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/mcp" and runtime.enable_mcp:
                if not self._check_origin() or not self._check_auth():
                    return
                sid = self.headers.get("Mcp-Session-Id")
                if sid:
                    mcp_sessions.discard(sid)
                self._send_bytes(204, b"", "application/json")
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/mcp" and runtime.enable_mcp:
                if not self._check_origin() or not self._check_auth():
                    return
                raw_len = self.headers.get("Content-Length")
                if raw_len is None:
                    self._send_json(400, {"error": "Missing Content-Length"})
                    return
                try:
                    length = int(raw_len)
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return
                if length < 0 or length > _MAX_BODY_BYTES:
                    self._send_json(413, {"error": "Invalid or oversized Content-Length"})
                    return
                try:
                    parsed = json.loads(self.rfile.read(length).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
                    return
                if not isinstance(parsed, dict):
                    self._send_json(400, {"error": "Expected JSON-RPC object"})
                    return
                resp = runtime.mcp_registry.handle_message(parsed)
                headers = {"MCP-Protocol-Version": DEFAULT_MCP_PROTOCOL_VERSION}
                if resp is None:
                    self._send_bytes(202, b"", "application/json", headers)
                    return
                if parsed.get("method") == "initialize" and "result" in resp:
                    sid = secrets.token_hex(16)
                    mcp_sessions.add(sid)
                    headers["Mcp-Session-Id"] = sid
                    headers["MCP-Protocol-Version"] = str(resp["result"].get("protocolVersion", DEFAULT_MCP_PROTOCOL_VERSION))
                self._send_json(200, resp, headers)
                return

            if not path.startswith("/api/"):
                self._send_json(404, {"error": "Not found"})
                return
            if not self._check_origin() or not self._check_auth() or not self._check_csrf():
                return

            body = self._read_json_body()
            if body is None:
                return

            try:
                if path == "/api/ingest/telegram":
                    raw_text = str(body.get("raw_text") or "").strip()
                    channel = str(body.get("channel") or "@tg_jobs")
                    if not raw_text:
                        self._send_json(400, {"error": "raw_text is required"})
                        return
                    parsed_tg = TelegramVacancyParser().parse_raw_post(raw_text, channel=channel)
                    rf = VacancyRedFlagDetector().analyze(parsed_tg.vacancy)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        res = runtime._build_pipeline(repo).process_vacancy(parsed_tg.vacancy, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": res.vacancy_id,
                            "title": res.title,
                            "state": res.state.value,
                            "reason": res.reason,
                            "tier1_score": res.tier1_score,
                            "judge_score": res.judge_score,
                            "red_flags": dataclasses.asdict(rf),
                        },
                    )
                    return

                if path == "/api/ingest/hh-live":
                    query_text = str(body.get("query") or "Python").strip()
                    area = str(body.get("area") or "").strip() or None
                    per_page = max(1, min(50, int(body.get("per_page", 5))))
                    hydrate_limit = max(0, min(20, int(body.get("hydrate_limit", 3))))
                    vacs = runtime.hh_client.fetch_vacancies_hydrated(
                        SearchQuerySpec(text=query_text, area=area, per_page=per_page),
                        detail_limit=hydrate_limit,
                    )
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        results = runtime._build_pipeline(repo).run_batch(vacs, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "count": len(results),
                            "results": [
                                {
                                    "vacancy_id": r.vacancy_id,
                                    "title": r.title,
                                    "employer_name": r.employer_name,
                                    "state": r.state.value,
                                    "tier1_score": r.tier1_score,
                                    "judge_score": r.judge_score,
                                    "reason": r.reason,
                                }
                                for r in results
                            ],
                        },
                    )
                    return

                if path.startswith("/api/applications/") and path.endswith("/approve"):
                    vid = unquote(path[len("/api/applications/") : -len("/approve")]).strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        rec = repo.get_application(vid)
                        if rec is None or not rec.cover_letter:
                            self._send_json(404, {"error": f"Draft not found for {vid}"})
                            return
                        mandate = runtime.mandate_authority.issue(
                            vid,
                            rec.resume_id or runtime.profile.resume_slots[0].resume_id,
                            rec.cover_letter,
                        )
                        submitted = runtime._build_pipeline(repo).approve_and_submit(vid, mandate=mandate)
                    self._send_json(200, {"vacancy_id": submitted.vacancy_id, "state": submitted.state.value})
                    return

                if path.startswith("/api/applications/") and path.endswith("/outcome"):
                    vid = unquote(path[len("/api/applications/") : -len("/outcome")]).strip()
                    outcome_raw = str(body.get("outcome") or "").upper().strip()
                    if outcome_raw not in _ALLOWED_OUTCOMES:
                        self._send_json(400, {"error": f"Invalid outcome: {outcome_raw}"})
                        return
                    target_state = ApplicationState(outcome_raw)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        rec = repo.get_application(vid)
                        if rec is None:
                            self._send_json(404, {"error": f"Application not found: {vid}"})
                            return
                        from_state = rec.state
                        event = ApplicationStateMachine.transition(
                            rec,
                            target_state,
                            f"WEB_OUTCOME:{target_state.value}",
                            now=utc_now(),
                        )
                        repo.commit_transition_atomic(rec, event)
                        if rec.resume_id:
                            arm_id = ThompsonSamplingRouter.make_arm_id(rec.resume_id, "direct_tech_bullets")
                            arms = {a.arm_id: a for a in repo.bandit_get_arms()}
                            if arm_id in arms:
                                router = ThompsonSamplingRouter()
                                updated_arm = router.update_arm_incremental(arms[arm_id], prev_outcome=from_state, outcome=target_state)
                                repo.bandit_upsert_arm(updated_arm)
                    self._send_json(200, {"vacancy_id": vid, "from": from_state.value, "state": target_state.value})
                    return

                if path == "/api/analyze/twin":
                    vid = str(body.get("vacancy_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vac = repo.get_vacancy(vid)
                    if vac is None:
                        self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                        return
                    twin = HH8ReaderDigitalTwin(runtime.policy).evaluate(vac, runtime.profile)
                    ats = ZeroFabricationResumeAdapter().adapt(vac, runtime.profile)
                    llm = build_llm_provider(runtime.policy, runtime.settings, provider_mode=runtime.llm_mode)
                    prep = InterviewPrepEngine(llm).build_prep_pack(vac, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": vid,
                            "hh_twin": dataclasses.asdict(twin),
                            "ats_score": dataclasses.asdict(ats.ats_score),
                            "truth_grounded": ats.truth_grounded,
                            "interview_topics": len(prep.topic_map),
                            "salary_brief": dataclasses.asdict(prep.salary_brief),
                        },
                    )
                    return

                if path == "/api/chat-draft":
                    vid = str(body.get("vacancy_id") or "vac_chat")
                    question = str(body.get("question") or "").strip()
                    if not question:
                        self._send_json(400, {"error": "question is required"})
                        return
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        llm = build_llm_provider(runtime.policy, runtime.settings, cache_repo=repo, provider_mode=runtime.llm_mode)
                        copilot = EmployerChatCoPilot(
                            llm,
                            clarification_repo=repo,
                            claim_verifier=ClaimVerifier(),
                            leak_guard=OutputLeakGuard(),
                        )
                        reply = copilot.draft_reply(ChatQuestion(vacancy_id=vid, text=question), runtime.profile)
                    self._send_json(200, dataclasses.asdict(reply))
                    return

                self._send_json(404, {"error": "Not found"})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    return _WebHandler


def create_web_dashboard_server(
    *,
    policy: ApplicationPolicy,
    profile: CandidateProfile,
    db_path: str | Path,
    review_dir: str | Path = "outputs/review_queue",
    policy_path: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8787,
    enable_mcp: bool = False,
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    llm_mode: str = "auto",
    hh_client: OfficialHHApiClient | None = None,
) -> tuple[ThreadingHTTPServer, _DashboardRuntime]:
    """Создаёт `ThreadingHTTPServer` локального Web Control Center (fail-closed для не-loopback)."""
    if not is_loopback_host(host) and not auth_token:
        raise ValueError("Non-loopback Web Control Center binding requires Bearer auth token (--auth-token-env)")
    runtime = _DashboardRuntime(
        policy=policy,
        profile=profile,
        db_path=db_path,
        review_dir=review_dir,
        policy_path=policy_path,
        enable_mcp=enable_mcp,
        llm_mode=llm_mode,
        hh_client=hh_client,
    )
    handler = _make_handler(
        runtime,
        auth_token=auth_token,
        allowed_origins=tuple(allowed_origins),
        mcp_sessions=set(),
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server, runtime


def serve_web_dashboard(
    *,
    policy: ApplicationPolicy,
    profile: CandidateProfile,
    db_path: str | Path,
    review_dir: str | Path = "outputs/review_queue",
    policy_path: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8787,
    enable_mcp: bool = False,
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    llm_mode: str = "auto",
    open_browser: bool = False,
) -> None:
    server, _ = create_web_dashboard_server(
        policy=policy,
        profile=profile,
        db_path=db_path,
        review_dir=review_dir,
        policy_path=policy_path,
        host=host,
        port=port,
        enable_mcp=enable_mcp,
        auth_token=auth_token,
        allowed_origins=allowed_origins,
        llm_mode=llm_mode,
    )
    raw_host = server.server_address[0]
    bound_host = raw_host.decode("ascii", errors="replace") if isinstance(raw_host, (bytes, bytearray)) else str(raw_host)
    bound_port = server.server_address[1]
    url = f"http://{bound_host}:{bound_port}/"
    sys.stderr.write(f"[hh-agent-web] Control Center listening on {url}" + (" (MCP at /mcp)\n" if enable_mcp else "\n"))
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()


def main_cli(argv: list[str] | None = None) -> int:
    """Точка входа `hh-agent-web`."""
    load_dotenv_file()
    parser = argparse.ArgumentParser(prog="hh-agent-web", description="hh-agent local Web Control Center")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--policy", default=os.environ.get("HH_AGENT_POLICY") or "config/config.example.toml")
    parser.add_argument("--profile", default=os.environ.get("HH_AGENT_PROFILE") or "data/fixtures/candidate_profile.example.json")
    parser.add_argument("--db", default=os.environ.get("HH_AGENT_DB") or "outputs/hh_agent.db")
    parser.add_argument("--review-dir", default="outputs/review_queue")
    parser.add_argument("--with-mcp", action="store_true")
    parser.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    parser.add_argument("--allowed-origin", action="append", default=[])
    parser.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args(argv)

    policy = load_policy(args.policy) if Path(args.policy).is_file() else ApplicationPolicy()
    profile = load_candidate_profile(args.profile)
    token = os.environ.get(args.auth_token_env) or None
    serve_web_dashboard(
        policy=policy,
        profile=profile,
        db_path=args.db,
        review_dir=args.review_dir,
        policy_path=args.policy,
        host=args.host,
        port=args.port,
        enable_mcp=args.with_mcp,
        auth_token=token,
        allowed_origins=tuple(args.allowed_origin),
        llm_mode=args.llm_mode,
        open_browser=args.open_browser,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
