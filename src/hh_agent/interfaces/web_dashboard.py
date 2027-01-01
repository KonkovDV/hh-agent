"""Локальная панель управления, API для работы с откликами и сервер MCP."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import html
import json
import re
import secrets
import sys
import tempfile
import threading
import traceback
import webbrowser
from collections.abc import Sequence
from datetime import datetime, timedelta
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, unquote, urlsplit

from hh_agent import __version__
from hh_agent.application.ats_templates import (
    build_application_submission_bundle,
    export_adapted_resume_docx,
    export_adapted_resume_json_resume,
    export_adapted_resume_latex,
    preview_llm_payload,
    verify_ats_roundtrip,
)
from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.chat_copilot import EmployerChatCoPilot
from hh_agent.application.claim_verifier import ClaimVerifier, OutputLeakGuard
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.draft_review import (
    approval_revision,
    batch_reviewer,
    build_screening_gap_report,
    describe_card_funnel_stage,
)
from hh_agent.application.express import analyze_vacancy_express
from hh_agent.application.fact_coach import audit_fact_ledger_star_car
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.followup import FollowupCadence
from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.ghost_jobs import detect_repost
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.interview_prep import InterviewPrepEngine, MockInterviewQuestion
from hh_agent.application.market_intelligence import (
    compare_offers,
    compute_employer_responsiveness,
    compute_funnel_pulse,
    compute_salary_quartiles,
    compute_sector_arbitrage,
)
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.monetization import (
    DOSSIER_CSP,
    build_consultant_client_dossier_html,
    build_monetization_overview,
)
from hh_agent.application.nlp_guard import extract_positive_tech_terms
from hh_agent.application.offer_stage import ContractCompanion, SalaryGapAnalyzer, generate_negotiation_draft
from hh_agent.application.online_quota import ActionableRecourseEngine
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.precision_strategy import (
    FunnelDiagnosticsEngine,
    PrecisionPortfolioPlanner,
    SearchRegime,
)
from hh_agent.application.profile_comparison import compare_profiles
from hh_agent.application.profile_merge import merge_candidate_profiles
from hh_agent.application.radar_tools import (
    KanbanTrackerEngine,
    TelegramVacancyParser,
    VacancyRedFlagDetector,
    parse_hh_jobposting_html,
)
from hh_agent.application.reply_watch import ReplyClassifier
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter, compute_keyword_gap_diff
from hh_agent.application.scoring import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS, ResumeSlotSelector, Tier1HybridScorer
from hh_agent.application.search_lab import compare_search
from hh_agent.application.search_review import calendar_entry, compare_stages, mark_overlaps, meeting_values
from hh_agent.application.skill_graph import analyze_career_gap
from hh_agent.application.story_bank import StoryBank
from hh_agent.domain.errors import (
    AlreadyRunningError,
    DraftChangedError,
    HHAgentError,
    HumanInterventionRequired,
    IllegalStateTransitionError,
    MandateError,
    SecurityViolationError,
)
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    ChatQuestion,
    ExecutionMode,
    SalaryRange,
    SearchQuerySpec,
    Vacancy,
    utc_now,
)
from hh_agent.domain.salary_tax import mrot_info_for_date
from hh_agent.domain.state_machine import ALLOWED_TRANSITIONS, ApplicationStateMachine
from hh_agent.infrastructure.agent_connect import connect_all_agents
from hh_agent.infrastructure.autopilot import AutopilotController
from hh_agent.infrastructure.backup import export_workspace_backup
from hh_agent.infrastructure.career_page_import import import_career_feed, reconcile_inbox_updates
from hh_agent.infrastructure.daily_backups import DailyBackups
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient, hh_api_access_advisory
from hh_agent.infrastructure.hh_oauth import HHOAuthClient, HHOAuthConfig
from hh_agent.infrastructure.interview import saved_interview
from hh_agent.infrastructure.llm_providers import classify_model_provenance
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.runtime_config import (
    build_llm_provider,
    file_revision,
    import_resume_text_to_profile,
    import_resume_to_profile,
    list_profile_snapshots,
    load_runtime_settings,
    rollback_profile_snapshot,
    save_profile_json,
)
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.infrastructure.vacancy_inbox import VacancyInbox
from hh_agent.safety import (
    BatchLimiter,
    ChallengeCooldown,
    CircuitBreaker,
    MandateAuthority,
    PacingController,
    PacingProfile,
    RollingDailyLimiter,
    WorkWindow,
    safe_slug,
)
from hh_agent.safety.jcs_merkle import build_journal_merkle

from .attestation_export import build_human_oversight_log, render_sarif_json
from .interview_ui import PREP_CSS, PREP_HTML, PREP_JS
from .mcp_http import (
    AgentHTTPHandler,
    handle_mcp_http_delete,
    handle_mcp_http_post,
    is_host_allowed,
    is_loopback_host,
    is_origin_allowed,
    safe_equal_str,
    sanitize_http_header,
)
from .mcp_server import MCPToolRegistry
from .meetings_ui import MEETINGS_CSS, MEETINGS_HTML, MEETINGS_JS
from .protocol_2027 import build_a2a_agent_card

_MAX_BODY_BYTES: Final = 8 * 1024 * 1024
_MAX_FEED_UPLOAD_BYTES: Final = 4 * 1024 * 1024
_MAX_WEB_FEED_PROCESS: Final = 64
_CSP_HEADER: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'"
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
.brand{font-weight:800;font-size:16px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.tabs{display:flex;gap:5px;flex-wrap:wrap}
button,.btn{font:inherit;cursor:pointer;border:1px solid var(--border);background:var(--surface);color:var(--ink);border-radius:7px;padding:6px 10px;font-weight:600;text-decoration:none;display:inline-flex;align-items:center;gap:4px;font-size:13px}
button.sm{padding:3px 7px;font-size:11px}
button:disabled{opacity:.6;cursor:default}
.jd-test{display:flex;align-items:center;gap:8px}
.jd-test input{width:auto;margin:0}
#express-card{grid-column:1/-1;min-width:0;overflow-wrap:anywhere}
#express-result{max-width:78ch}
#express-result h3{margin-top:12px}
button.primary,.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
[data-theme="dark"] button.primary,[data-theme="dark"] .btn.primary{color:#0b1120}
button.tab.active{background:var(--accent);border-color:var(--accent);color:#fff}
[data-theme="dark"] button.tab.active{color:#0b1120}
main{max-width:1240px;margin:0 auto;padding:16px 20px}
.panel{display:none}.panel.active{display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}
.grid-1{display:grid;grid-template-columns:1fr;gap:12px;margin-top:12px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:14px}
.kpi-val{font-family:var(--mono);font-size:21px;font-weight:800;color:var(--accent)}
.kpi-lbl{font-size:12px;color:var(--muted)}
.meta{font-size:12px;color:var(--muted);font-family:var(--mono)}
.row{display:flex;gap:7px;flex-wrap:wrap;align-items:center;margin-top:8px}
textarea,input,select{width:100%;padding:7px 9px;border:1px solid var(--border);border-radius:7px;background:var(--alt);color:var(--ink);font-family:var(--sans);margin-top:4px;font-size:13px}
textarea{min-height:110px;font-family:var(--mono);font-size:12px}
pre{background:var(--alt);border:1px solid var(--border);border-radius:8px;padding:10px;overflow:auto;font-family:var(--mono);font-size:12px;white-space:pre-wrap;max-height:420px;margin:8px 0 0}
.chip{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;font-family:var(--mono)}
.ok{background:var(--pass-bg);color:var(--pass)}.warn{background:var(--warn-bg);color:var(--warn)}.err{background:var(--fail-bg);color:var(--fail)}
.status-bar{padding:8px 12px;border-radius:8px;background:var(--alt);border:1px solid var(--border);margin-bottom:12px;font-size:13px}
.auth-bar{padding:12px 14px;border-radius:10px;background:var(--warn-bg);border:1px solid var(--warn);margin-bottom:12px}
.hidden{display:none}
label{display:block;font-weight:600;margin-top:8px;font-size:12px;color:var(--muted)}
h2{margin:0 0 10px;font-size:18px}
h3{margin:0 0 6px;font-size:15px}
.kanban{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}
.col{background:var(--alt);border:1px solid var(--border);border-radius:9px;padding:10px}
.col-item{background:var(--surface);border:1px solid var(--border);border-radius:7px;padding:8px;margin-top:6px;font-size:12px}
.reminders{margin-bottom:12px}
.letter{font-family:var(--sans);font-size:14px;line-height:1.55;max-height:none;overflow-wrap:anywhere}
.review{border-block:1px solid var(--border);margin:12px 0;padding:10px 0;overflow-wrap:anywhere}
.review summary{cursor:pointer;font-weight:650;color:var(--accent)}
.review li{margin-top:10px}
.review label{display:flex;align-items:baseline;gap:9px;font-size:14px;color:var(--ink);cursor:pointer}
.review input{width:auto;accent-color:var(--accent)}
.review ol{list-style:none;padding-left:0}
.review p{margin:4px 0}
.review ul{padding-left:22px}
.note{color:var(--muted);font-size:13px}
button:disabled{opacity:.55;cursor:not-allowed}
:focus-visible{outline:3px solid var(--accent);outline-offset:3px}
.mb{margin-bottom:12px}
""" + PREP_CSS + MEETINGS_CSS

_DASHBOARD_JS: Final = """(() => {
  "use strict";
  const csrfMeta = document.querySelector('meta[name="hh-csrf"]');
  const CSRF = csrfMeta ? csrfMeta.content : "";
  const TOKEN_KEY = "hh_agent_bearer";
  let currentState = null;
  let lastPrepPack = null;

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };

  function getToken() {
    try { return sessionStorage.getItem(TOKEN_KEY) || ""; } catch (_) { return ""; }
  }
  function setToken(tok) {
    try {
      if (tok) sessionStorage.setItem(TOKEN_KEY, tok.trim());
      else sessionStorage.removeItem(TOKEN_KEY);
    } catch (_) { /* ignore */ }
  }
  function authHeaders(extra) {
    const h = Object.assign({}, extra || {});
    const tok = getToken();
    if (tok) h.Authorization = "Bearer " + tok;
    return h;
  }
  function setStatus(msg, tone) {
    const bar = document.getElementById("status-bar");
    bar.textContent = msg;
    bar.className = "status-bar " + (tone === "err" ? "err" : tone === "warn" ? "warn" : "ok");
  }
  function showAuthBar(show) {
    const bar = document.getElementById("auth-bar");
    if (bar) bar.classList.toggle("hidden", !show);
  }

  async function apiGet(path) {
    const res = await fetch(path, { headers: authHeaders({ Accept: "application/json" }) });
    if (res.status === 401) {
      showAuthBar(true);
      throw new Error("Требуется Bearer-токен (HH_AGENT_MCP_TOKEN из .env)");
    }
    if (!res.ok) throw new Error(await res.text());
    showAuthBar(false);
    return res.json();
  }

  async function apiPost(path, body) {
    const res = await fetch(path, {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json", "X-HH-Agent-CSRF": CSRF }),
      body: JSON.stringify(body || {}),
    });
    if (res.status === 401) {
      showAuthBar(true);
      throw new Error("Требуется Bearer-токен (HH_AGENT_MCP_TOKEN из .env)");
    }
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || JSON.stringify(data));
    showAuthBar(false);
    return data;
  }

  async function openProtectedBlob(path, filename, download) {
    try {
      const res = await fetch(path, { headers: authHeaders({}) });
      if (res.status === 401) {
        showAuthBar(true);
        setStatus("Введите Bearer-токен для доступа к " + path, "warn");
        return;
      }
      if (!res.ok) throw new Error(await res.text());
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      if (download) {
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
      } else {
        window.open(url, "_blank", "noopener,noreferrer");
      }
      setTimeout(() => URL.revokeObjectURL(url), 15000);
    } catch (e) {
      setStatus("Ошибка выгрузки: " + e.message, "err");
    }
  }

  function populateVacancySelects(state) {
    const vacs = state.vacancies || [];
    ["twin-vac-select", "prep-vac-select", "meeting-vac"].forEach((id) => {
      const sel = document.getElementById(id);
      if (!sel) return;
      const prev = sel.value;
      sel.textContent = "";
      if (!vacs.length) {
        sel.appendChild(el("option", "", "— загрузите вакансии —"));
        return;
      }
      vacs.forEach((v) => {
        const opt = el("option", "", v.vacancy_id + " · " + v.title + " (" + v.employer_name + ")");
        opt.value = v.vacancy_id;
        sel.appendChild(opt);
      });
      if (prev && vacs.some((v) => v.vacancy_id === prev)) sel.value = prev;
    });
  }

  const sourceLabels = {
    self_declared: "Со слов кандидата", github_public: "Публичный проект на GitHub",
    hh_test: "Тест hh.ru", etk_verified: "Электронная трудовая книжка",
    gosuslugi_skill: "Навык на Госуслугах"
  };

  function renderReview(card, review, onChange) {
    if (review.status !== "ready") {
      const reason = review.status === "profile_changed" ? "В профиле изменились источники." :
        review.status === "changed" ? "Текст и сохранённый разбор расходятся." : "Для этого письма нет разбора.";
      card.appendChild(el("p", "warn", reason + " Обновите черновик перед одобрением."));
      return;
    }
    if (review.below_threshold) {
      card.appendChild(el("p", "warn", "Оценка ниже текущего порога отбора. Пересмотрите требования вакансии."));
    }
    const detail = el("details", "review");
    detail.appendChild(el("summary", "", "Факты в письме · " + review.evidence.length +
      "   /   Вопросы для проверки · " + review.gaps.length));
    detail.appendChild(el("p", "note", "Источники указаны в профиле. Сервис не проверял их у работодателя или на площадке."));
    const facts = el("ol");
    if (review.evidence.length > 1) {
      detail.appendChild(el("p", "", "Снимите отметку, чтобы убрать пример из письма. Затем сохраните выбор."));
    }
    review.evidence.forEach((fact) => {
      const entry = el("li");
      const label = el("label");
      if (review.evidence.length > 1) {
        const check = el("input");
        check.type = "checkbox";
        check.checked = true;
        check.value = fact.fact_id;
        check.addEventListener("change", () => {
          const kept = Array.from(facts.querySelectorAll("input:checked"), (node) => node.value);
          onChange(kept.length === review.evidence.length ? null : kept);
        });
        label.appendChild(check);
      }
      label.appendChild(el("strong", "", fact.criteria.join(" · ")));
      entry.appendChild(label);
      entry.appendChild(el("p", "", fact.exact_claim));
      entry.appendChild(el("p", "note", fact.personal_role || "Личная роль не указана. Уточните свой вклад."));
      entry.appendChild(el("span", "meta", (sourceLabels[fact.verification_status] || "Метка профиля") + " · " + fact.fact_id));
      facts.appendChild(entry);
    });
    detail.appendChild(facts);
    if (review.gaps.length) {
      detail.appendChild(el("h3", "", "Что уточнить до отклика"));
      const gaps = el("ul");
      review.gaps.forEach((gap) => {
        const entry = el("li");
        const status = gap.verdict === "partially" ? "Есть смежный опыт" : "Пример не найден";
        entry.appendChild(el("span", "chip warn", status));
        entry.appendChild(el("span", "", " " + gap.criterion_text + (gap.is_mandatory ? " (обязательно)" : "")));
        gaps.appendChild(entry);
      });
      detail.appendChild(gaps);
    }
    card.appendChild(detail);
  }

  function renderQueue(state) {
    const remBox = document.getElementById("reminders-box");
    remBox.textContent = "";
    const reminders = (state.kanban && state.kanban.reminders) || [];
    if (reminders.length) {
      const rCard = el("div", "card reminders");
      rCard.appendChild(el("h3", "", "SLA-напоминания (" + reminders.length + ")"));
      reminders.forEach((r) => {
        const line = el("div", "row");
        line.appendChild(el("span", "chip " + (r.severity === "critical" ? "err" : "warn"), r.code));
        line.appendChild(el("span", "", r.vacancy_id + ": " + r.message));
        rCard.appendChild(line);
      });
      remBox.appendChild(rCard);
    }

    const box = document.getElementById("queue-list");
    box.textContent = "";
    const items = state.review_items || [];
    if (!items.length) {
      box.appendChild(el("div", "card", "Пока нет черновиков. Откройте «Вакансии» и вставьте описание позиции."));
      return;
    }
    items.forEach((it) => {
      const card = el("div", "card");
      const employer = it.employer_name ? " · " + it.employer_name : "";
      card.appendChild(el("h3", "", (it.title || it.vacancy_id) + employer));
      const stage = { AWAITING_APPROVAL: "На проверке", APPROVED: "Одобрено", PAUSED_HUMAN_ACTION: "Нужно ваше решение" };
      const score = it.pause_reason === "VACANCY_CHANGED" || it.judge_score == null ? "" : " · Локальная оценка " + Math.round(it.judge_score * 100) + " из 100";
      const format = { concise_star: "Короткое письмо", osint_problem_fit: "С вопросом о задаче", direct_tech_bullets: "Примеры из резюме" };
      const style = it.cover_letter ? " · " + (format[it.letter_style] || "Письмо") : "";
      card.appendChild(el("div", "note", stage[it.state] + style + score + " · " + it.vacancy_id));
      if (it.funnel_stage && it.funnel_stage.needs_action_label) {
        const fs = it.funnel_stage;
        const smf = fs.skip_missing_facts || {};
        const reqInfo = smf.total_requirements > 0
          ? " · Факты: " + smf.confirmed_count + "/" + smf.total_requirements
          : "";
        const warnCodes = { needs_resume_facts: 1, needs_human_unpause: 1, closed_remove: 1, rejected_by_filter: 1 };
        const chipCls = warnCodes[fs.needs_action_code] ? "chip warn" : "chip ok";
        card.appendChild(el("div", chipCls, fs.needs_action_label + reqInfo));
        if (Array.isArray(smf.missing_criteria) && smf.missing_criteria.length) {
          card.appendChild(
            el("div", "note", "Неподтверждённые требования: " + smf.missing_criteria.slice(0, 4).join(", "))
          );
        }
      }
      const pause = {
        NO_CRITERIA: "Требования не распознаны. Выберите одно условие из текста вакансии.",
        QUALIFICATION_UNKNOWN: "Уточните информацию в резюме и сохраните профиль.",
        VACANCY_CHANGED: "Условия вакансии изменились. Отправка по старому черновику приостановлена.",
        EMPLOYER_TEST_REQUIRED: "В вакансии есть тест. Откройте её на площадке.",
        EXTERNAL_RESPONSE_URL: "Требуется внешняя форма. Сверьте её на сайте работодателя."
      };
      if (it.pause_reason) card.appendChild(el("div", "chip warn", pause[it.pause_reason] || it.pause_reason));
      if (it.pause_reason === "NO_CRITERIA" || it.pause_reason === "QUALIFICATION_UNKNOWN") {
        const field = el("input");
        if (it.requirement_text) {
          card.appendChild(el("p", "prep-source", it.requirement_text));
          field.maxLength = 100;
          field.placeholder = "Скопируйте фрагмент с требованием";
          field.setAttribute("aria-label", "Требование из текста");
          card.appendChild(field);
        }
        (it.clarification || []).forEach(c => card.append(el("p","note",c.quote),el("p","",c.question)));
        const bCheck = el("button","primary","Проверить заново");
        bCheck.addEventListener("click", async () => {
          bCheck.disabled = true;
          try {
            const data = await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/recheck",
                                       {requirement:field.value});
            setStatus(pause[data.reason] || ("Повторная оценка · " + data.reason), "ok");
            await refresh();
          } catch (e) { setStatus(e.message,"err"); }
          finally { bCheck.disabled = false; }
        });
        card.appendChild(bCheck);
      }
      if (it.pause_reason === "VACANCY_CHANGED") it.cover_letter = null;
      if (it.cover_letter) {
        card.appendChild(el("pre", "letter", it.cover_letter));
        if (it.cover_letter.includes("[Ваше имя]")) {
          card.appendChild(el("p", "warn", "Перед отправкой замените подпись «[Ваше имя]»."));
        }
      }
      const row = el("div", "row");
      const bCopy = el("button", "sm", "Копировать письмо");
      if (it.state === "AWAITING_APPROVAL") {
        const bDraft = el("button", "primary", "Одобрить черновик");
        bDraft.disabled = it.review.status !== "ready";
        bDraft.addEventListener("click", async () => {
          bDraft.disabled = true;
          try {
            await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/approve", { revision: it.review.revision });
            setStatus("Черновик одобрен. Подтвердите отправку после отклика на hh.ru.", "ok");
            await refresh();
          } catch (e) { setStatus(e.message, "err"); bDraft.disabled = false; }
        });
        row.appendChild(bDraft);
        const bRedraft = el("button", "sm", "Обновить черновик");
        let selected = null;
        renderReview(card, it.review, (kept) => {
          selected = kept;
          bDraft.disabled = kept !== null;
          bCopy.disabled = kept !== null;
          bRedraft.disabled = kept !== null && kept.length === 0;
          bRedraft.textContent = kept === null ? "Обновить черновик" :
            kept.length ? "Сохранить выбор" : "Выберите хотя бы один пример";
        });
        bRedraft.addEventListener("click", async () => {
          try {
            bRedraft.disabled = true;
            bDraft.disabled = true;
            const request = selected === null ? { revision: it.review.revision, reselect_slot: it.review.status === "profile_changed" } :
              { fact_ids: selected, revision: it.review.revision };
            await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/redraft", request);
            setStatus("Черновик обновлён. Сверьте факты перед одобрением.", "ok");
            await refresh();
          } catch (e) {
            setStatus(e.message, "err");
            bRedraft.disabled = false;
            bDraft.disabled = it.review.status !== "ready" || selected !== null;
          }
        });
        row.appendChild(bRedraft);
      }
      if (it.state === "APPROVED") {
        if (it.review.status !== "ready") {
          card.appendChild(el("p", "warn", "Письмо было одобрено раньше. Если ещё не отправили его, отзовите одобрение и обновите черновик. Если уже отправили, отметьте отправку."));
        }
        const approval = { approval_revision: it.approval_revision };
        const bRevoke = el("button", "sm", "Отозвать одобрение");
        bRevoke.addEventListener("click", async () => {
          bRevoke.disabled = true;
          try {
            await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/revoke", approval);
            setStatus("Письмо снова на проверке. Отклик не отмечен как отправленный.", "ok");
            await refresh();
          } catch (e) { bRevoke.disabled = false; setStatus(e.message, "err"); }
        });
        row.appendChild(bRevoke);
        const bConf = el("button", "primary", "Я отправил отклик на hh.ru");
        bConf.addEventListener("click", async () => {
          try {
            const r = await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/confirm-sent", approval);
            setStatus("Отправка зафиксирована: " + r.vacancy_id + " -> " + r.state, "ok");
            await refresh();
          } catch (e) { setStatus("Ошибка подтверждения: " + e.message, "err"); }
        });
        row.appendChild(bConf);
      }
      if (it.cover_letter) {
        bCopy.disabled = it.review.status !== "ready";
        bCopy.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(it.cover_letter);
            setStatus("Письмо скопировано для " + it.vacancy_id, "ok");
          } catch (_) {
            setStatus("Буфер обмена недоступен", "warn");
          }
        });
        row.appendChild(bCopy);
      }
      if (it.hh_url && it.hh_url.startsWith("https://hh.ru/vacancy/") && /^[0-9]+$/.test(it.vacancy_id)) {
        const aHh = el("a", "btn", "hh.ru");
        aHh.href = it.hh_url;
        aHh.target = "_blank";
        aHh.rel = "noopener noreferrer";
        row.appendChild(aHh);
      }
      const bTwin = el("button", "sm", "Сверить с резюме");
      bTwin.addEventListener("click", () => runTwinAndRecourse(it.vacancy_id));
      row.appendChild(bTwin);
      const bPrep = el("button", "sm", "Подготовка к интервью");
      bPrep.addEventListener("click", () => runPrepPack(it.vacancy_id));
      row.appendChild(bPrep);
      const bHtml = el("button", "sm", "Открыть резюме");
      bHtml.addEventListener("click", () => openProtectedBlob(resumeUrl("html", it.vacancy_id), "resume_" + it.vacancy_id + ".html", false));
      row.appendChild(bHtml);
      const bRej = el("button", "sm", "Отклонить");
      bRej.addEventListener("click", async () => {
        try {
          await apiPost("/api/applications/" + encodeURIComponent(it.vacancy_id) + "/outcome", { outcome: "WITHDRAWN" });
          setStatus("Переведено в WITHDRAWN: " + it.vacancy_id, "ok");
          await refresh();
        } catch (e) { setStatus("Ошибка: " + e.message, "err"); }
      });
      row.appendChild(bRej);
      card.appendChild(row);
      card.appendChild(vacancyHistory(it.vacancy_id));
      box.appendChild(card);
    });
  }

  function vacancyHistory(vid) {
    const details = el("details");
    details.appendChild(el("summary", "", "История условий и оценок"));
    const output = el("div", "note");
    details.appendChild(output);
    const names = {
      title:"должность", employer_id:"код работодателя", employer_name:"работодатель", area:"город",
      work_format:"формат работы", professional_role:"специализация", key_skills:"навыки",
      description:"описание", salary:"оплата", archived:"статус архива", has_test:"тест",
      response_url:"внешняя форма", response_letter_required:"нужно ли письмо"
    };
    const date = value => new Date(value).toLocaleString("ru-RU");
    let loading = false;
    details.addEventListener("toggle", async () => {
      if (!details.open || loading) return;
      loading = true;
      output.textContent = "Загружаем историю…";
      try {
        const data = await apiGet("/api/applications/" + encodeURIComponent(vid) + "/history");
        output.replaceChildren(el("p", "", "Последние изменения при импорте"));
        if (!data.versions.length) output.appendChild(el("p","","Версий пока нет."));
        for (const v of data.versions) {
          const changes = v.fields.map(k => names[k] || k).join(", ") || "исходная запись";
          output.appendChild(el("p","","№ " + v.version + " · " + date(v.at) + " · " + changes));
        }
        if (data.assessments.length) output.appendChild(el("p","","Оценки по данным профиля"));
        for (const a of data.assessments) {
          const score = a.score == null ? "нужно уточнение" : Math.round(a.score * 100) + " из 100";
          const count = a.total ? " · совпадений " + a.confirmed + " из " + a.total : " · нет требований";
          output.appendChild(el("p","",date(a.at) + " · " + score + count));
        }
      } catch (_) {
        output.textContent = "История недоступна. Проверьте доступ и откройте раздел ещё раз.";
      } finally { loading = false; }
    });
    return details;
  }

  function nextOutcomesFor(stateName) {
    if (stateName === "SUBMITTED" || stateName === "UNCERTAIN") return ["VIEWED", "CHAT_AI_FOLLOWUP", "INVITED", "REJECTED", "WITHDRAWN"];
    if (stateName === "VIEWED") return ["CHAT_AI_FOLLOWUP", "INVITED", "REJECTED", "WITHDRAWN"];
    if (stateName === "CHAT_AI_FOLLOWUP") return ["VIEWED", "INVITED", "REJECTED", "WITHDRAWN"];
    if (stateName === "AWAITING_APPROVAL" || stateName === "PAUSED_HUMAN_ACTION") return ["WITHDRAWN"];
    return [];
  }

  function renderKanban(state) {
    const kpis = document.getElementById("funnel-kpis");
    kpis.textContent = "";
    const byState = (state.funnel && state.funnel.by_state) || {};
    [
      ["Вакансий в БД", (state.vacancies || []).length],
      ["Всего карточек", state.kanban.total_cards],
      ["На ревью", (state.kanban.columns.TO_REVIEW || []).length],
      ["Отправлено", byState.SUBMITTED || 0],
      ["Приглашений", byState.INVITED || 0],
      ["Clarifications", state.clarifications_count || 0],
      ["Audit Chain", state.integrity.audit_chain_ok ? "OK" : "ERR"],
      ["Consistency", state.integrity.state_event_consistency_ok ? "OK" : "ERR"],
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
        item.appendChild(el("div", "meta", cd.state + (cd.judge_score == null ? "" : " · " + Math.round(cd.judge_score * 100) + " из 100")));
        item.appendChild(vacancyHistory(cd.vacancy_id));
        const actions = nextOutcomesFor(cd.state);
        if (actions.length) {
          const row = el("div", "row");
          actions.forEach((out) => {
            const btn = el("button", "sm", out);
            btn.addEventListener("click", async () => {
              try {
                await apiPost("/api/applications/" + encodeURIComponent(cd.vacancy_id) + "/outcome", { outcome: out });
                setStatus(cd.vacancy_id + " -> " + out + " (Bandit обновлён)", "ok");
                await refresh();
              } catch (e) { setStatus("Ошибка перехода: " + e.message, "err"); }
            });
            row.appendChild(btn);
          });
          item.appendChild(row);
        }
        c.appendChild(item);
      });
      board.appendChild(c);
    });
  }

  function renderProfile(state) {
    const box = document.getElementById("profile-view");
    box.textContent = "";
    const info = el("div", "card");
    info.appendChild(el("h3", "", "Состояние системы (v" + state.version + ")"));
    info.appendChild(el("pre", "", JSON.stringify({
      profile_meta: state.profile_meta,
      db_name: state.db_name,
      mcp_enabled: state.mcp_enabled,
      integrity: state.integrity,
      slots: state.slots,
      bandit_arms: state.bandit_arms,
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

  async function loadClarifications() {
    try {
      const data = await apiGet("/api/clarifications");
      const box = document.getElementById("clarifications-list");
      box.textContent = "";
      const items = data.items || [];
      if (!items.length) {
        box.appendChild(el("div", "meta", "Пока нет сохранённых ответов."));
        return;
      }
      items.forEach((c) => {
        const row = el("div", "col-item");
        row.appendChild(el("strong", "", c.question_pattern));
        row.appendChild(el("div", "", c.answer_text));
        row.appendChild(el("div", "meta", "active=" + c.active + " · id=" + c.clarification_id));
        if (c.active) {
          const bRev = el("button", "sm", "Отозвать");
          bRev.addEventListener("click", async () => {
            await apiPost("/api/clarifications", { action: "revoke", clarification_id: c.clarification_id });
            await loadClarifications();
            await refresh();
          });
          row.appendChild(bRev);
        }
        box.appendChild(row);
      });
    } catch (_) { /* handled in refresh */ }
  }

  function resumeUrl(format, vid) {
    const scope = document.getElementById("resume-contacts").value;
    return "/api/resume-" + format + "/" + encodeURIComponent(vid) + "?channels=" + encodeURIComponent(scope);
  }

  function renderEvidence(report) {
    const box = document.getElementById("resume-evidence");
    box.replaceChildren();
    box.appendChild(el("h3", "", "Факты в резюме для " + report.vacancy_id));
    box.appendChild(el("p", "meta", "Источник указан в профиле. Программа не запрашивает подтверждение у работодателя или сервиса."));
    const sources = {
      self_declared: "Со слов кандидата", hh_test: "Тест hh.ru", github_public: "GitHub",
      etk_verified: "Электронная трудовая книжка", gosuslugi_skill: "Госуслуги"
    };
    const facts = report.evidence || [];
    if (!facts.length) box.appendChild(el("p", "warn", "В резюме нет фактов опыта. Дополните профиль."));
    for (const fact of facts) {
      const item = el("div", "col-item");
      item.appendChild(el("div", "", fact.exact_claim));
      const source = sources[fact.verification_status] || "Источник не указан";
      item.appendChild(el("div", "meta", fact.fact_id + " · " + source));
      if (fact.matched_skills) item.appendChild(el("div", "meta", "Совпадения — " + fact.matched_skills));
      box.appendChild(item);
    }
    const missing = report.ats_score.missing_keywords || [];
    if (missing.length) box.appendChild(el("p", "warn", "Нет совпадений в тексте — " + missing.join(", ")));
  }

  async function runTwinAndRecourse(vid) {
    switchTab("twin");
    document.getElementById("twin-vac-id").value = vid;
    try {
      document.getElementById("resume-evidence").replaceChildren();
      document.getElementById("twin-out").textContent = "";
      const twin = await apiPost("/api/analyze/twin", { vacancy_id: vid });
      renderEvidence(twin);
      const rec = await apiPost("/api/recourse", { vacancy_id: vid, target_score: 0.75 });
      document.getElementById("twin-out").textContent = JSON.stringify({ twin_and_ats: twin, recourse: rec }, null, 2);
      setStatus("Готов разбор вакансии " + vid, "ok");
    } catch (e) {
      setStatus("Ошибка анализа: " + e.message, "err");
    }
  }

""" + PREP_JS + MEETINGS_JS + """
  function renderWizardStatus(state) {
    const oa = document.getElementById("wizard-oauth-status");
    if (oa && state.oauth) {
      oa.textContent = state.oauth.connected
        ? "Подключено (" + state.oauth.source + ")"
        : (state.oauth.oauth_configured
          ? "OAuth настроен — нажмите кнопку ниже для входа на hh.ru."
          : "OAuth 2.0 не задан в .env (HH_CLIENT_ID / HH_CLIENT_SECRET). Доступен ручной ввод и Telegram.");
    }
    if (state.autopilot) renderAutopilot(state.autopilot);
    if (state.inbox) renderInbox(state.inbox);
  }

  function renderInbox(st) {
    const inbox = document.getElementById("inbox-status");
    if (inbox && st) {
      const notes = {
        starting: "Проверяем папку вакансий…",
        paused: "Папка вакансий на паузе. Для продолжения уберите файл .pause.",
        missing: "Папка вакансий недоступна. Проверьте подключение каталога.",
        error: "Не удалось прочитать папку. Повторим через 5 секунд.",
        profile_required: "Импорт из папки ждёт сохранённого профиля."
      };
      inbox.hidden = false;
      inbox.textContent = notes[st.state] || ("Локальная папка · обработано " + st.processed +
        " · повторы " + st.duplicates + " · ожидают " + st.pending + " · не распознано " + st.invalid +
        " · повторим " + st.retrying + ". Сохраните вакансии в формате TXT, MD, HTML, JSON или CSV. Отклики отправляете вы.");
    }
  }

  async function refresh() {
    try {
      currentState = await apiGet("/api/state");
      populateVacancySelects(currentState);
      renderQueue(currentState);
      renderKanban(currentState);
      renderProfile(currentState);
      renderWizardStatus(currentState);
    } catch (e) {
      setStatus(e.message, "warn");
    }
  }

  function switchTab(id) {
    document.querySelectorAll("button.tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === id));
    document.querySelectorAll("section.panel").forEach((p) => p.classList.toggle("active", p.id === "panel-" + id));
    if (id === "wizard") updateAutopilot();
    else clearTimeout(inboxTimer);
    if (id === "prep") loadClarifications();
    if (id === "meetings") loadMeetings();
  }

  document.querySelectorAll("button.tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  document.getElementById("theme-btn").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", cur);
  });
  document.getElementById("refresh-btn").addEventListener("click", refresh);

  document.getElementById("btn-save-token").addEventListener("click", async () => {
    setToken(document.getElementById("bearer-input").value);
    document.getElementById("bearer-input").value = "";
    await refresh();
  });
  document.getElementById("btn-clear-token").addEventListener("click", () => {
    setToken("");
    showAuthBar(true);
    setStatus("Токен очищен из sessionStorage", "warn");
  });

  async function seedDemo() {
    if (!window.confirm("Добавить учебные вакансии в текущую базу? Для отдельной демобазы запустите scripts/launch.py --demo.")) return;
    setStatus("Загружаю учебные вакансии…", "ok");
    try {
      const res = await apiPost("/api/demo/seed", {});
      document.getElementById("plan-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Загружено демо-вакансий: " + res.count, "ok");
      await refresh();
    } catch (e) { setStatus("Ошибка seed: " + e.message, "err"); }
  }
  document.getElementById("btn-demo-seed").addEventListener("click", seedDemo);
  document.getElementById("btn-demo-seed-2").addEventListener("click", seedDemo);

  document.getElementById("btn-search-lab").addEventListener("click", async () => {
    const out = document.getElementById("plan-out");
    try {
      const data = await apiPost("/api/search-lab", {});
      const names = {title:"название", skills:"название или навыки", description:"описание"};
      const summary = (name, row) => name + " · проверено " + row.checked + " · все обязательные подтверждены у "
        + row.full_at_k + " · пустых мест " + row.empty + " · Q@" + data.k + " = " + row.q_at_k.toFixed(3);
      const lines = ["Локальное сравнение среди готовых карточек из последних 100 вакансий.",
        summary("По названию", data.strict), summary("С расширением", data.expanded),
        "Q — средняя оценка требований. Пустое место даёт ноль. Лимит проверок " + data.budget + ".", ""];
      for (const hit of data.expanded.results) {
        const count = hit.mandatory ? hit.confirmed + "/" + hit.mandatory + " обязательных" : "нет обязательных";
        const terms = hit.matched_terms.length ? " (" + hit.matched_terms.join(", ") + ")" : "";
        lines.push(data.titles[hit.vacancy_id] + " · " + names[hit.wave] + terms + " · " + count);
      }
      if (!data.expanded.results.length) lines.push("Проверьте требования в карточках или добавьте вакансию.");
      out.textContent = lines.join("\\n");
    } catch (e) { out.textContent = "Не удалось сравнить поиск. " + e.message; }
  });

  document.getElementById("btn-plan-day").addEventListener("click", async () => {
    try {
      const regime = document.getElementById("plan-regime").value;
      const activeInterviews = Number(document.getElementById("plan-interviews").value || 0);
      const res = await apiPost("/api/plan-day", { regime, active_interviews_week: activeInterviews });
      document.getElementById("plan-out").textContent = JSON.stringify(res, null, 2);
      setStatus("План дня готов (режим=" + regime + ", выбрано=" + (res.selected || []).length + ")", "ok");
    } catch (e) { setStatus("Ошибка plan-day: " + e.message, "err"); }
  });

  document.getElementById("btn-scorecard").addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/scorecard", {});
      document.getElementById("plan-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Сравнение готово (" + res.count + " вакансий)", "ok");
    } catch (e) { setStatus("Ошибка scorecard: " + e.message, "err"); }
  });

  document.getElementById("btn-career-gap").addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/career-gap", {});
      document.getElementById("plan-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Топ навык career_gap: " + (res.top_unlock_skill || "не выявлен"), "ok");
    } catch (e) { setStatus("Ошибка career-gap: " + e.message, "err"); }
  });

  document.getElementById("btn-market-pulse").addEventListener("click", async () => {
    try {
      const res = await apiGet("/api/market-pulse");
      document.getElementById("market-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Market Pulse и квартили ЗП обновлены", "ok");
    } catch (e) { setStatus("Ошибка market-pulse: " + e.message, "err"); }
  });

  document.getElementById("btn-batch-ingest").addEventListener("click", async () => {
    try {
      const raw_batch = document.getElementById("batch-text").value;
      const channel = document.getElementById("batch-channel").value || "@batch_jobs";
      const res = await apiPost("/api/ingest/batch", { raw_batch, channel });
      document.getElementById("ingest-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Batch обработан: " + res.count + " вакансий", "ok");
      await refresh();
    } catch (e) { setStatus("Ошибка batch ingest: " + e.message, "err"); }
  });

  document.getElementById("btn-prompt-preview").addEventListener("click", async () => {
    try {
      const text = document.getElementById("pp-text").value;
      const res = await apiPost("/api/prompt-preview", { text });
      document.getElementById("pp-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Очищено ПДн-фрагментов: " + res.pii_removed_count, "ok");
    } catch (e) { setStatus("Ошибка prompt-preview: " + e.message, "err"); }
  });

  document.getElementById("btn-hh-live").addEventListener("click", async () => {
    const query = document.getElementById("hh-query").value;
    const area = document.getElementById("hh-area").value;
    const perPage = Number(document.getElementById("hh-per-page").value || 5);
    const hydrate = Number(document.getElementById("hh-hydrate").value || 3);
    setStatus("Загрузка живых вакансий из api.hh.ru...", "ok");
    try {
      const res = await apiPost("/api/ingest/hh-live", { query, area, per_page: perPage, hydrate_limit: hydrate });
      document.getElementById("ingest-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Обработано вакансий: " + res.count, "ok");
      await refresh();
    } catch (e) {
      document.getElementById("ingest-out").textContent = e.message;
      setStatus(e.message, "err");
      document.getElementById("jd-desc").focus();
    }
  });

  document.getElementById("btn-tg-ingest").addEventListener("click", async () => {
    const raw_text = document.getElementById("tg-text").value;
    const channel = document.getElementById("tg-channel").value;
    try {
      const res = await apiPost("/api/ingest/telegram", { raw_text, channel });
      document.getElementById("ingest-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Пост обработан: " + res.vacancy_id + " -> " + res.state, "ok");
      await refresh();
    } catch (e) { setStatus("Ошибка разбора: " + e.message, "err"); }
  });

  document.getElementById("btn-jd-ingest").addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/ingest/jd", {
        url: document.getElementById("jd-url").value,
        title: document.getElementById("jd-title").value,
        employer_name: document.getElementById("jd-employer").value,
        area: document.getElementById("jd-area").value,
        work_format: document.getElementById("jd-format").value,
        salary_text: document.getElementById("jd-salary").value,
        has_test: document.getElementById("jd-test").checked,
        description: document.getElementById("jd-desc").value,
      });
      document.getElementById("ingest-out").textContent = JSON.stringify(res, null, 2);
      const note = {SKIPPED_DUPLICATE:"Вакансия уже есть в истории.",VACANCY_CHANGED:"Условия изменились. Проверьте карточку.",
        QUALIFICATION_UNKNOWN:"Уточните опыт в очереди.",NO_CRITERIA:"Выберите требование в очереди.",
        CUTOFF_VETO:"Обязательное условие не выполнено.",EXTERNAL_RESPONSE_URL:"Требуется внешняя форма.",
        EMPLOYER_TEST_REQUIRED:"У работодателя есть обязательный тест."};
      setStatus(note[res.reason] || (res.state === "AWAITING_APPROVAL" ? "Черновик в очереди на проверку." :
        "Результат разбора · " + res.reason), "ok");
      await refresh();
    } catch (e) { setStatus("Ошибка JD ingest: " + e.message, "err"); }
  });

  document.getElementById("twin-vac-select").addEventListener("change", (ev) => {
    document.getElementById("twin-vac-id").value = ev.target.value;
  });
  document.getElementById("prep-vac-select").addEventListener("change", (ev) => {
    resetPrep();
    document.getElementById("prep-vac-id").value = ev.target.value;
  });

  document.getElementById("btn-run-twin").addEventListener("click", () => {
    const vid = document.getElementById("twin-vac-id").value.trim() || document.getElementById("twin-vac-select").value;
    if (vid) runTwinAndRecourse(vid);
  });
  document.getElementById("btn-open-ats").addEventListener("click", () => {
    const vid = document.getElementById("twin-vac-id").value.trim() || document.getElementById("twin-vac-select").value;
    if (vid) openProtectedBlob(resumeUrl("html", vid), "resume_" + vid + ".html", false);
  });
  document.getElementById("btn-dl-tex").addEventListener("click", () => {
    const vid = document.getElementById("twin-vac-id").value.trim() || document.getElementById("twin-vac-select").value;
    if (vid) openProtectedBlob(resumeUrl("tex", vid), "resume_" + vid + ".tex", true);
  });
  document.getElementById("btn-dl-jr").addEventListener("click", () => {
    const vid = document.getElementById("twin-vac-id").value.trim() || document.getElementById("twin-vac-select").value;
    if (vid) openProtectedBlob(resumeUrl("json", vid), "resume_" + vid + ".json", true);
  });
  document.getElementById("btn-dl-docx").addEventListener("click", () => {
    const vid = document.getElementById("twin-vac-id").value.trim() || document.getElementById("twin-vac-select").value;
    if (vid) openProtectedBlob(resumeUrl("docx", vid), "resume_" + vid + ".docx", true);
  });

  document.getElementById("btn-run-prep").addEventListener("click", () => {
    const vid = document.getElementById("prep-vac-id").value.trim() || document.getElementById("prep-vac-select").value;
    runPrepPack(vid);
  });
  document.getElementById("btn-chat-draft").addEventListener("click", async () => {
    const vacancy_id = document.getElementById("chat-vac-id").value.trim() || "vac_chat";
    const question = document.getElementById("chat-q").value.trim();
    if (!question) return;
    try {
      const res = await apiPost("/api/chat-draft", { vacancy_id, question });
      document.getElementById("prep-out").textContent = JSON.stringify(res, null, 2);
      setStatus("Черновик ответа для чата готов", "ok");
    } catch (e) { setStatus("Ошибка chat-draft: " + e.message, "err"); }
  });

  document.getElementById("btn-add-clarify").addEventListener("click", async () => {
    const question_pattern = document.getElementById("clr-q").value.trim();
    const answer_text = document.getElementById("clr-a").value.trim();
    if (!question_pattern || !answer_text) return;
    try {
      await apiPost("/api/clarifications", { question_pattern, answer_text });
      document.getElementById("clr-q").value = "";
      document.getElementById("clr-a").value = "";
      await loadClarifications();
      await refresh();
      setStatus("Ответ сохранён", "ok");
    } catch (e) { setStatus("Ошибка сохранения: " + e.message, "err"); }
  });

  const inputResume = document.getElementById("imp-text");
  const inputFormat = document.getElementById("imp-format");
  const previewProfile = document.getElementById("btn-profile-preview");
  const saveProfile = document.getElementById("btn-import-profile");
  const reviewBox = document.getElementById("imp-out");
  const resumeInput = () => ({raw_text: inputResume.value, format: inputFormat.value, persist: true});
  let importRevision = null;
  let inputVersion = 0;
  function resetComparison() {
    importRevision = null;
    inputVersion += 1;
    saveProfile.disabled = true;
    reviewBox.replaceChildren();
  }
  inputResume.addEventListener("input", resetComparison);
  inputFormat.addEventListener("change", resetComparison);
  document.getElementById("btn-profile-cancel").addEventListener("click", () => {
    inputResume.value = "";
    resetComparison();
    setStatus("Ввод очищен. Текущий профиль сохранён.", "ok");
  });

  function renderComparison(data) {
    const result = data.comparison;
    const summary = profile => (profile.titles.join(", ") || "Без должности") + " · резюме " + profile.slots
      + " · фактов " + profile.facts + " · стаж в годах " + profile.years;
    reviewBox.append(el("h3", "", "Что изменится при замене"),
      el("p", "", "Сейчас — " + summary(result.current)),
      el("p", "", "После импорта — " + summary(result.proposed)));
    const labels = {email:"почта", phone:"телефон", telegram:"Telegram", city:"город", education:"образование"};
    if (result.missing_fields.length) {
      reviewBox.append(el("p", "err", "В новом профиле пропадут поля — "
        + result.missing_fields.map(name => labels[name]).join(", ")));
    }
    const dates = result.date_changes;
    if (dates.count) {
      reviewBox.append(el("h4", "", "Проверьте даты · " + dates.count));
      const periods = rows => rows.map(d => (d.start || "начало неизвестно") + " — " + (d.end || "конец не указан")).join(", ");
      for (const item of dates.examples) {
        reviewBox.append(el("p", "", item.company + " · " + item.role),
          el("div", "", "Сейчас — " + periods(item.current)), el("div", "", "Будет — " + periods(item.proposed)));
        if (item.truncated) reviewBox.append(el("small", "", "Длинный список периодов сокращён."));
      }
      if (dates.count > dates.examples.length) reviewBox.append(el("small", "", "Показаны первые 25 расхождений."));
    }
    const groups = [
      ["removed", "Исчезнут из профиля"], ["added", "Новые формулировки"],
      ["shared", "Есть в обоих резюме"], ["duplicates", "Повторяются в новом резюме"]
    ];
    for (const [name, title] of groups) {
      const group = result[name];
      const details = el("details");
      details.append(el("summary", "", title + " · " + group.count));
      details.open = name === "removed" && group.count > 0;
      if (group.count) {
        const list = el("ul");
        for (const text of group.examples) list.append(el("li", "", text));
        details.append(list);
        if (group.count > group.examples.length) details.append(el("small", "", "Показаны первые 25 формулировок."));
      }
      reviewBox.append(details);
    }
    reviewBox.append(el("p", "", "При замене прежние записи не переносятся. Совпадение текста не подтверждает опыт."));
    if (!data.will_persist) reviewBox.append(el("p", "err", "Профиль изменится только до перезапуска сервера."));
  }

  previewProfile.addEventListener("click", async () => {
    resetComparison();
    const version = inputVersion;
    previewProfile.disabled = true;
    try {
      const data = await apiPost("/api/profile/preview", resumeInput());
      if (version !== inputVersion) return;
      renderComparison(data);
      importRevision = data.revision;
      saveProfile.disabled = false;
      setStatus("Сравнение готово. Профиль пока не изменён.", "ok");
    } catch (e) {
      if (version === inputVersion) setStatus("Ошибка сравнения. " + e.message, "err");
    } finally { previewProfile.disabled = false; }
  });
  saveProfile.addEventListener("click", async () => {
    if (!importRevision) return;
    const controls = [previewProfile, inputResume, inputFormat, document.getElementById("btn-profile-cancel")];
    controls.forEach(node => { node.disabled = true; });
    saveProfile.disabled = true;
    try {
      const res = await apiPost("/api/profile/import", {...resumeInput(), revision: importRevision});
      inputResume.value = "";
      resetComparison();
      resetPrep();
      reviewBox.textContent = "Профиль обновлён. Резюме " + res.slots_count + ", фактов " + res.facts_count + ".";
      setStatus("Проверьте ранее созданные черновики.", "ok");
    } catch (e) {
      resetComparison();
      setStatus("Ошибка импорта. " + e.message, "err");
      return;
    } finally { controls.forEach(node => { node.disabled = false; }); }
    await refresh();
  });

  document.getElementById("btn-export-csv").addEventListener("click", () => openProtectedBlob("/api/export/csv", "hh_agent_funnel.csv", true));
  document.getElementById("btn-export-sarif").addEventListener("click", () => openProtectedBlob("/api/export/sarif", "hh_agent_audit.sarif.json", true));
  document.getElementById("btn-export-backup").addEventListener("click", () => openProtectedBlob("/api/workspace/backup", "hh_agent_backup.zip", true));

  // Wizard: 1-click file upload, OAuth 2.0, Autopilot, Antigravity & Codex connect
  const wizUploadBtn = document.getElementById("btn-wizard-upload");
  if (wizUploadBtn) {
    wizUploadBtn.addEventListener("click", async () => {
      const inp = document.getElementById("wizard-resume-file");
      const out = document.getElementById("wizard-upload-out");
      if (!inp || !inp.files || !inp.files.length) {
        setStatus("Выберите файл резюме (.docx, .txt, .md или .json).", "warn");
        return;
      }
      const file = inp.files[0];
      wizUploadBtn.disabled = true;
      try {
        const b64 = await new Promise((resolve, reject) => {
          const rd = new FileReader();
          rd.onload = () => {
            const raw = String(rd.result || "");
            const idx = raw.indexOf(",");
            resolve(idx >= 0 ? raw.slice(idx + 1) : raw);
          };
          rd.onerror = () => reject(new Error("Не удалось прочитать файл"));
          rd.readAsDataURL(file);
        });
        const res = await apiPost("/api/profile/upload-file", { filename: file.name, content_b64: b64 });
        if (out) out.textContent = "Профиль загружен (" + file.name + "): слотов " + res.slots_count + ", фактов " + res.facts_count + ".";
        setStatus("Резюме импортировано из файла " + file.name, "ok");
        await refresh();
      } catch (e) {
        if (out) out.textContent = "Ошибка: " + e.message;
        setStatus("Ошибка загрузки файла: " + e.message, "err");
      } finally { wizUploadBtn.disabled = false; }
    });
  }

  const oauthBtn = document.getElementById("btn-oauth-start");
  if (oauthBtn) {
    oauthBtn.addEventListener("click", async () => {
      try {
        const data = await apiGet("/api/hh/oauth/start");
        window.open(data.authorize_url, "_blank", "noopener,noreferrer");
        setStatus("Открыта официальная страница входа hh.ru OAuth 2.0.", "ok");
      } catch (e) {
        setStatus("OAuth 2.0: " + e.message, "warn");
      }
    });
  }

  function apPayload() {
    const qRaw = (document.getElementById("ap-queries")?.value || "Python Backend").trim();
    const queries = qRaw.split(",").map(s => s.trim()).filter(Boolean);
    const area = (document.getElementById("ap-area")?.value || "1").trim();
    const interval = parseInt(document.getElementById("ap-interval")?.value || "60", 10) || 60;
    return { queries: queries.length ? queries : ["Python Backend"], area, interval_minutes: interval };
  }
  const apOut = document.getElementById("ap-out");
  const btnApStart = document.getElementById("btn-ap-start");
  const btnApOnce = document.getElementById("btn-ap-once");
  const btnApStop = document.getElementById("btn-ap-stop");
  const apSummary = document.getElementById("ap-summary");
  let apTimer, apRevision = 0;

  function renderAutopilot(st) {
    clearTimeout(apTimer);
    if (!apSummary) return;
    const busy = st.running || st.cycle_active;
    btnApStart.disabled = btnApOnce.disabled = busy;
    btnApStop.disabled = !busy || st.stopping;
    for (const id of ["ap-queries", "ap-area", "ap-interval"]) {
      document.getElementById(id).disabled = busy;
    }
    let message = st.cycles_completed ? "Автопилот остановлен." : "Автопилот выключен.";
    if (st.stopping) message = "Пауза запрошена. Завершаем текущую операцию…";
    else if (st.cycle_active) message = "Идёт поиск и разбор вакансий…";
    else if (st.paused_reason) message = "На паузе. " + (st.paused_guidance || st.paused_reason);
    else if (st.running) message = "Следующий запуск — " + new Date(st.next_run_at).toLocaleString("ru-RU") + ".";
    if (!st.cycle_active && st.cycles_completed) message += " Обработано за последний цикл — " + st.last_processed + ".";
    apSummary.textContent = message;
    apOut.textContent = JSON.stringify(st, null, 2);
    if (busy) apTimer = setTimeout(updateAutopilot, st.cycle_active ? 1500 : 10000);
  }

  let inboxTimer;
  async function updateInbox() {
    clearTimeout(inboxTimer);
    if (!currentState?.inbox || !document.getElementById("panel-wizard").classList.contains("active")) return;
    if (!document.hidden) {
      try {
        renderInbox(await apiGet("/api/inbox/status"));
      } catch (e) {
        setStatus(e.message, "warn");
        return;
      }
    }
    clearTimeout(inboxTimer);
    inboxTimer = setTimeout(updateInbox, 5000);
  }

  async function updateAutopilot() {
    updateInbox();
    if (!document.getElementById("panel-wizard").classList.contains("active")) return;
    const rev = ++apRevision;
    try {
      const st = await apiGet("/api/autopilot/status");
      if (rev === apRevision) renderAutopilot(st);
    } catch (e) {
      if (rev === apRevision) setStatus("Не удалось проверить состояние автопилота. " + e.message, "warn");
    }
  }

  async function controlAutopilot(action) {
    clearTimeout(apTimer);
    const rev = ++apRevision;
    btnApStart.disabled = btnApOnce.disabled = true;
    btnApStop.disabled = action === "stop";
    apSummary.textContent = action === "stop" ? "Запрашиваем паузу…" : "Запускаем поиск…";
    try {
      const st = await apiPost("/api/autopilot/" + action, action === "stop" ? {} : apPayload());
      if (rev === apRevision) renderAutopilot(st);
      if (action === "run-once") await refresh();
    } catch (e) {
      if (rev !== apRevision) return;
      setStatus("Ошибка автопилота. " + e.message, "err");
      await updateAutopilot();
    }
  }
  btnApStart.addEventListener("click", () => controlAutopilot("start"));
  btnApOnce.addEventListener("click", () => controlAutopilot("run-once"));
  btnApStop.addEventListener("click", () => controlAutopilot("stop"));

  const agentsOut = document.getElementById("agents-out");
  const btnConnectAgents = document.getElementById("btn-connect-agents");
  const btnProbeAgents = document.getElementById("btn-probe-agents");
  if (btnConnectAgents) btnConnectAgents.addEventListener("click", async () => {
    btnConnectAgents.disabled = true;
    try {
      const res = await apiPost("/api/agents/connect", { verify_live: true });
      if (agentsOut) agentsOut.textContent = JSON.stringify(res, null, 2);
      if (res.host_setup_required) {
        setStatus("Запустите указанную команду на компьютере с клиентами.", "info");
      } else if (!res.live_probe || !res.live_probe.reachable) {
        setStatus("MCP недоступен или вернул неверный каталог. Настройки сохранены без изменений.", "err");
      } else {
        setStatus("Сервер подтвердил 28 инструментов для чтения. Обновите список MCP в клиентах.", "ok");
      }
    } catch (e) { setStatus("Ошибка подключения агентов: " + e.message, "err"); }
    finally { btnConnectAgents.disabled = false; }
  });
  if (btnProbeAgents) btnProbeAgents.addEventListener("click", async () => {
    try {
      const res = await apiGet("/api/agents/status");
      if (agentsOut) agentsOut.textContent = JSON.stringify(res, null, 2);
      setStatus(res.host_setup_required ? "Настройте клиенты на компьютере с IDE." : "Проверены файлы настроек клиентов.", "ok");
    } catch (e) { setStatus("Ошибка проверки агентов: " + e.message, "err"); }
  });

  const btnExpress = document.getElementById("btn-express-run");
  const expressText = document.getElementById("express-text");
  const expressUrl = document.getElementById("express-url");
  const expressTest = document.getElementById("express-test");
  const expressResult = document.getElementById("express-result");
  let expressRevision = 0;
  for (const field of [expressText, expressUrl, expressTest]) {
    field.addEventListener("input", () => {
      expressRevision++;
      expressResult.replaceChildren();
    });
  }

  function transferVacancy(data, res) {
    const field = key => document.getElementById("jd-" + key);
    const filled = ["desc", "title", "url", "employer", "salary"].some(k => field(k).value.trim())
      || field("test").checked || field("area").value !== "Москва" || field("format").selectedIndex !== 0;
    if (filled && !window.confirm("Заменить заполненные поля в разделе «Вакансии»?")) return;
    for (const key of ["title", "employer", "salary"]) field(key).value = "";
    field("desc").value = data.description;
    field("test").checked = data.has_test;
    field("url").value = data.url;
    field("area").value = res.area;
    field("format").value = res.work_format;
    switchTab("ingest");
    field("desc").focus();
    setStatus("Текст перенесён. Проверьте поля и нажмите «Оценить вакансию», чтобы сохранить результат.", "ok");
  }

  function renderExpress(res, data) {
    const box = expressResult;
    box.replaceChildren();
    const letter = res.cover_letter;
    const ready = letter.status === "draft";
    const steps = el("div", "review");
    steps.appendChild(el("h3", "", res.verdict_ru));
    for (const step of res.next_steps) steps.appendChild(el("p", "", step));
    box.appendChild(steps);

    const gap = res.keyword_gap_diff;
    if (gap) {
      box.appendChild(el("h3", "", res.selected_resume_title));
      const { judge, ats_score_10: ats } = res.scores;
      if (judge != null && ats != null) {
        box.appendChild(el("p", "meta", "Совпадение " + Math.round(judge * 100) + "% · Оформление резюме " + ats + "/10"));
        box.appendChild(el("p", "note", "Оценка по тексту вакансии. Вероятность приглашения неизвестна."));
      }
      const groups = [
        ["Совпали", gap.exact_matches],
        ["Смежные навыки", gap.transferable_implied.map(t => t.skill + " через " + t.via)],
        ["В резюме не найдены", gap.genuine_gaps]
      ];
      for (const [label, terms] of groups) {
        if (terms.length) box.appendChild(el("p", "", label + " — " + terms.join(", ")));
      }
    }
    const questions = (res.red_flags?.findings || []).filter(f => f.severity !== "info");
    if (questions.length) {
      box.appendChild(el("h3", "", "Что уточнить у работодателя"));
      for (const f of questions) box.appendChild(el("p", "col-item", f.question_to_ask));
    }
    if (ready) {
      box.appendChild(el("h3", "", "Черновик письма"));
      box.appendChild(el("pre", "letter", letter.text));
      const facts = el("details", "review");
      facts.appendChild(el("summary", "", "Факты из профиля · " + letter.evidence.length));
      for (const fact of letter.evidence) {
        const item = el("div", "col-item");
        item.appendChild(el("strong", "", fact.criteria.join(", ")));
        item.appendChild(el("p", "", fact.exact_claim));
        if (fact.personal_role) item.appendChild(el("p", "", fact.personal_role));
        const source = sourceLabels[fact.verification_status] || "Источник не указан";
        item.appendChild(el("p", "meta", "Метка профиля · " + source + " · " + fact.fact_id));
        facts.appendChild(item);
      }
      box.appendChild(facts);
    }
    if (ready || ["NO_CRITERIA", "QUALIFICATION_UNKNOWN"].includes(res.decision_reason)) {
      const transfer = el("button", "", "Перенести текст в «Вакансии»");
      transfer.type = "button";
      transfer.addEventListener("click", () => transferVacancy(data, res));
      box.appendChild(transfer);
    }
    const details = el("details", "review");
    details.appendChild(el("summary", "", "Подробности разбора · JSON"));
    const output = el("pre", "", JSON.stringify(res, null, 2));
    output.id = "express-out";
    details.appendChild(output);
    box.appendChild(details);
    setStatus(res.verdict_ru, ready ? "ok" : "warn");
  }

  btnExpress.addEventListener("click", async () => {
    const data = { description: expressText.value.trim(), url: expressUrl.value.trim(), has_test: expressTest.checked };
    if (!data.description) { setStatus("Вставьте текст вакансии.", "warn"); expressText.focus(); return; }
    const rev = ++expressRevision;
    btnExpress.disabled = true;
    expressResult.textContent = "Разбираем вакансию…";
    try {
      const res = await apiPost("/api/express", data);
      if (rev === expressRevision) renderExpress(res, data);
    } catch (e) {
      if (rev === expressRevision) {
        expressResult.textContent = e.message;
        setStatus("Ошибка экспресс-разбора. " + e.message, "err");
      }
    } finally { btnExpress.disabled = false; }
  });

  const aaOut = document.getElementById("aa-out");
  const bindClick = (id, fn) => {
    const node = document.getElementById(id);
    if (node) node.addEventListener("click", fn);
  };
  bindClick("btn-sb-load", async () => {
    try { aaOut.textContent = JSON.stringify(await apiGet("/api/story-bank"), null, 2); }
    catch (e) { setStatus(e.message, "err"); }
  });
  bindClick("btn-sb-adapt", async () => {
    try {
      const q = document.getElementById("aa-story-q").value.trim();
      aaOut.textContent = JSON.stringify(await apiPost("/api/story-bank/adapt", { question: q }), null, 2);
    } catch (e) { setStatus(e.message, "err"); }
  });
  bindClick("btn-fu-sched", async () => {
    try {
      const vid = document.getElementById("aa-vac-id").value.trim();
      aaOut.textContent = JSON.stringify(await apiPost("/api/followup/schedule", { vacancy_id: vid }), null, 2);
    } catch (e) { setStatus(e.message, "err"); }
  });
  bindClick("btn-fu-draft", async () => {
    try {
      const vid = document.getElementById("aa-vac-id").value.trim();
      aaOut.textContent = JSON.stringify(await apiPost("/api/followup/draft", { vacancy_id: vid }), null, 2);
    } catch (e) { setStatus(e.message, "err"); }
  });
  bindClick("btn-reply-cls", async () => {
    try {
      const vid = document.getElementById("aa-vac-id").value.trim();
      const text = document.getElementById("aa-reply-text").value;
      aaOut.textContent = JSON.stringify(await apiPost("/api/reply/classify", { vacancy_id: vid, text }), null, 2);
    } catch (e) { setStatus(e.message, "err"); }
  });
  bindClick("btn-gj-scan", async () => {
    try { aaOut.textContent = JSON.stringify(await apiGet("/api/ghost-jobs/scan"), null, 2); }
    catch (e) { setStatus(e.message, "err"); }
  });
  bindClick("btn-offer-read", async () => {
    try {
      const text = document.getElementById("aa-contract-text").value;
      aaOut.textContent = JSON.stringify(await apiPost("/api/offer/read", { contract_text: text }), null, 2);
    } catch (e) { setStatus(e.message, "err"); }
  });
  bindClick("btn-offer-gap", async () => {
    try {
      const desired = Number(document.getElementById("aa-gap-desired").value);
      const advertised = Number(document.getElementById("aa-gap-adv").value || 0) || null;
      const offered = Number(document.getElementById("aa-gap-offered").value);
      aaOut.textContent = JSON.stringify(await apiPost("/api/offer/salary-gap", { desired_net_rub: desired, advertised_amount: advertised, offered_amount: offered }), null, 2);
    } catch (e) { setStatus(e.message, "err"); }
  });

  bindClick("btn-export-oversight", () => openProtectedBlob("/api/export/oversight-log", "hh_agent_oversight_log.json", true));
  bindClick("btn-wizard-oversight", () => openProtectedBlob("/api/export/oversight-log", "hh_agent_oversight_log.json", true));
  bindClick("btn-load-monetization", async () => {
    const out = document.getElementById("monetization-out");
    try {
      const data = await apiGet("/api/monetization/overview");
      if (out) out.textContent = JSON.stringify(data, null, 2);
      setStatus("Open-Core: " + data.channels_count + " каналов, ядро MIT бесплатно (симуляция).", "ok");
    } catch (e) {
      if (out) out.textContent = "Ошибка: " + e.message;
      setStatus("Ошибка загрузки модели монетизации: " + e.message, "err");
    }
  });
  bindClick("btn-download-dossier", () => {
    const vidEl = document.getElementById("dossier-vid");
    const brandEl = document.getElementById("dossier-brand");
    const vid = vidEl ? vidEl.value.trim() : "";
    if (!vid) {
      setStatus("Введите vacancy_id для выгрузки white-label досье.", "warn");
      return;
    }
    const brand = brandEl ? brandEl.value.trim() : "";
    const qs = brand ? "?brand=" + encodeURIComponent(brand) : "";
    openProtectedBlob("/api/consultant-dossier/" + encodeURIComponent(vid) + qs, "dossier_" + vid + ".html", true);
  });
  bindClick("btn-readiness-2027", async () => {
    const out = document.getElementById("readiness-2027-out");
    try {
      const data = await apiGet("/api/readiness-2027");
      if (out) out.textContent = JSON.stringify(data, null, 2);
      const mrot = data.mrot ? data.mrot.gross_rub + " ₽ (" + data.mrot.year + ")" : "—";
      const days = data.hh_api_pivot && data.hh_api_pivot.days_until_cutoff !== undefined ? data.hh_api_pivot.days_until_cutoff : "—";
      setStatus("Готовность 2027: МРОТ " + mrot + ", до пивота API hh.ru: " + days + " дн.", "ok");
    } catch (e) {
      if (out) out.textContent = "Ошибка: " + e.message;
      setStatus("Готовность 2027: " + e.message, "err");
    }
  });
  const feedUploadBtn = document.getElementById("btn-feed-upload");
  if (feedUploadBtn) {
    feedUploadBtn.addEventListener("click", async () => {
      const inp = document.getElementById("feed-upload-file");
      const out = document.getElementById("feed-upload-out");
      if (!inp || !inp.files || !inp.files.length) {
        setStatus("Выберите файл фида (.json, .csv, .html или .htm).", "warn");
        return;
      }
      const file = inp.files[0];
      feedUploadBtn.disabled = true;
      try {
        const b64 = await new Promise((resolve, reject) => {
          const rd = new FileReader();
          rd.onload = () => {
            const raw = String(rd.result || "");
            const idx = raw.indexOf(",");
            resolve(idx >= 0 ? raw.slice(idx + 1) : raw);
          };
          rd.onerror = () => reject(new Error("Не удалось прочитать файл"));
          rd.readAsDataURL(file);
        });
        const res = await apiPost("/api/ingest/career-feed", { filename: file.name, content_b64: b64 });
        const count = Array.isArray(res.processed) ? res.processed.length : 0;
        const more = res.remaining_count ? " Без оценки осталось " + res.remaining_count + ". Загрузите этот файл ещё раз." : "";
        const paused = res.review_count ? " На ручной проверке " + res.review_count + "." : "";
        if (out) out.textContent = "Обработано " + count + ", отклонено строк " + (res.invalid_rows || 0) + "." + paused + more;
        setStatus("Файл обработан локально. Отклики не отправлялись.", "ok");
        await refresh();
      } catch (e) {
        if (out) out.textContent = "Ошибка: " + e.message;
        setStatus("Ошибка импорта фида: " + e.message, "err");
      } finally { feedUploadBtn.disabled = false; }
    });
  }

  refresh();
})();
"""


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset, tuple)):
        return list(obj)
    return str(obj)


def _resolve_fixture_path(filename: str) -> Path:
    candidates = (
        Path("data/fixtures") / filename,
        Path(__file__).resolve().parents[3] / "data" / "fixtures" / filename,
        Path("/app/data/fixtures") / filename,
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"Fixture not found: {filename}")


def _render_dashboard_html(csrf_token: str, *, mcp_enabled: bool, automatic_submission: bool = False) -> str:
    submission_notice = (
        "В настройках разрешена автоматическая отправка. При доступе к API оба варианта запуска "
        "могут отправить отклики без отдельного подтверждения."
        if automatic_submission else "Автоматическая отправка откликов выключена."
    )
    esc_csrf = html.escape(csrf_token, quote=True)
    mcp_note = "MCP: /mcp active" if mcp_enabled else "MCP: disabled"
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta name="hh-csrf" content="{esc_csrf}">'
        f"<title>hh-agent v{__version__} — Вакансии и отклики</title>"
        '<link rel="stylesheet" href="/styles.css"></head><body>'
        "<header>"
        f'<div class="brand">hh-agent v{__version__} <span class="chip ok">{mcp_note}</span></div>'
        '<nav class="tabs">'
        '<button type="button" class="tab active" data-tab="queue">Очередь</button>'
        '<button type="button" class="tab" data-tab="wizard">Старт и Автопилот</button>'
        '<button type="button" class="tab" data-tab="kanban">Отклики</button>'
        '<button type="button" class="tab" data-tab="ingest">Вакансии</button>'
        '<button type="button" class="tab" data-tab="twin">Резюме</button>'
        '<button type="button" class="tab" data-tab="prep">Собеседование</button>'
        '<button type="button" class="tab" data-tab="meetings">Встречи и сравнение</button>'
        '<button type="button" class="tab" data-tab="after-apply">After Apply</button>'
        '<button type="button" class="tab" data-tab="profile">Профиль</button>'
        "</nav>"
        '<div class="row"><button type="button" id="refresh-btn">Обновить</button>'
        '<button type="button" id="theme-btn">Тема</button></div>'
        "</header>"
        '<main>'
        '<div id="auth-bar" class="auth-bar hidden">'
        '<strong>Вход в защищённый режим (Docker / non-loopback)</strong>'
        '<div class="meta">Введите значение <code>HH_AGENT_MCP_TOKEN</code> из вашего локального <code>.env</code> (хранится только в sessionStorage вкладки).</div>'
        '<div class="row"><input id="bearer-input" type="password" placeholder="Bearer token">'
        '<button type="button" class="primary" id="btn-save-token">Войти</button>'
        '<button type="button" id="btn-clear-token">Очистить</button></div></div>'
        '<div id="status-bar" class="status-bar">Проверьте профиль, добавьте вакансию и сверьте черновик перед отправкой.</div>'
        # Tab 1: Mission & Queue
        '<section id="panel-queue" class="panel active">'
        '<h2>Черновики и задачи</h2>'
        '<div class="card mb"><div class="grid">'
        '<div><h3>Быстрый запуск</h3><div class="row">'
        '<button type="button" class="primary" id="btn-demo-seed">Добавить учебные вакансии</button>'
        '<button type="button" id="btn-plan-day">План дня</button>'
        '<button type="button" id="btn-search-lab">Сравнить способы поиска</button>'
        '<button type="button" id="btn-scorecard">Сравнить вакансии</button>'
        '<button type="button" id="btn-career-gap">Недостающие навыки</button></div></div>'
        '<div><label for="plan-regime">Режим портфеля</label>'
        '<select id="plan-regime"><option value="core_precision">core_precision (10–25/день)</option>'
        '<option value="calm_pace">calm_pace (Спокойный темп: <=5/день, <=45 мин)</option>'
        '<option value="niche_sniper">niche_sniper (2–6/день)</option>'
        '<option value="cold_start_explore">cold_start_explore (20–45/день)</option>'
        '<option value="passive_upgrade">passive_upgrade</option></select></div>'
        '<div><label for="plan-interviews">Активных интервью на неделе</label>'
        '<input id="plan-interviews" type="number" min="0" max="20" value="0"></div></div>'
        '<pre id="plan-out"></pre></div>'
        '<div id="reminders-box"></div><div id="queue-list" class="grid"></div></section>'
        # Tab 1b: Out-of-the-Box Wizard, OAuth 2.0, Autopilot & Antigravity/Codex Connect
        '<section id="panel-wizard" class="panel"><h2>Быстрый запуск «из коробки» и автопилот</h2>'
        '<div class="grid">'
        '<div class="card"><h3>1. Загрузите ваше резюме</h3>'
        '<label for="wizard-resume-file">Файл резюме (.docx, .txt, .md или .json)</label>'
        '<input id="wizard-resume-file" type="file" accept=".docx,.txt,.md,.json">'
        '<div class="row"><button type="button" class="primary" id="btn-wizard-upload">Загрузить и сохранить профиль</button></div>'
        '<div id="wizard-upload-out" class="meta"></div></div>'
        '<div class="card"><h3>2. Подключение к hh.ru (OAuth 2.0)</h3>'
        '<div id="wizard-oauth-status" class="meta">Статус OAuth проверяется...</div>'
        '<div class="row"><button type="button" class="primary" id="btn-oauth-start">Войти через официальный hh.ru OAuth 2.0</button></div>'
        '<p class="note">Если API hh.ru ограничен для вашего аккаунта, автопилот поставит задачу на паузу и вы сможете добавлять вакансии через вкладку «Вакансии» или Telegram.</p></div>'
        '<div class="card"><h3>3. Поиск по расписанию</h3>'
        f'<p><strong>{submission_notice}</strong></p>'
        '<label for="ap-queries">Поисковые запросы (через запятую)</label><input id="ap-queries" value="Python Backend">'
        '<label for="ap-area">Город (area ID: 1=Москва, 2=СПб)</label><input id="ap-area" value="1">'
        '<label for="ap-interval">Интервал запуска (мин)</label><input id="ap-interval" type="number" min="5" max="1440" value="60">'
        '<div class="row"><button type="button" class="primary" id="btn-ap-start">Запустить автопилот</button>'
        '<button type="button" id="btn-ap-once">Прогнать 1 цикл</button>'
        '<button type="button" id="btn-ap-stop">Пауза</button></div>'
        '<p id="inbox-status" role="status" hidden></p>'
        '<p id="ap-summary" role="status" aria-live="polite"></p>'
        '<details><summary>Параметры и результаты цикла</summary><pre id="ap-out"></pre></details></div>'
        '<div class="card"><h3>4. Подключить Antigravity и Codex (MCP)</h3>'
        '<p class="note">Клиенты читают ключ через локальный мост. При запуске в Docker выполните команду подключения на компьютере с клиентами.</p>'
        '<div class="row"><button type="button" class="primary" id="btn-connect-agents">Подключить Antigravity и Codex</button>'
        '<button type="button" id="btn-probe-agents">Проверить статус конфигов</button></div>'
        '<pre id="agents-out"></pre></div>'
        '<div class="card" id="express-card"><h3>5. Экспресс-разбор вакансии</h3>'
        '<p class="note">Сверка с текущим резюме. Вакансия не сохраняется, отклик не отправляется.</p>'
        '<label for="express-text">Текст вакансии</label>'
        '<textarea id="express-text" placeholder="Вставьте описание, требования и условия работы"></textarea>'
        '<label for="express-url">Ссылка на вакансию или внешнюю форму, если есть</label>'
        '<input id="express-url" type="url" placeholder="https://hh.ru/vacancy/…">'
        '<label class="jd-test"><input type="checkbox" id="express-test">Есть обязательный тест</label>'
        '<div class="row"><button type="button" class="primary" id="btn-express-run">Разобрать вакансию</button></div>'
        '<div id="express-result" aria-live="polite"></div></div>'
        '<div class="card"><h3>6. Готовность 2027 и импорт фидов (без API hh.ru)</h3>'
        '<p class="note">Загрузка локальных выгрузок карьерных страниц (.json, .csv, .html, .htm) без скрапинга и без автоотправки.</p>'
        '<label for="feed-upload-file">Файл фида или HTML-страница вакансии</label>'
        '<input id="feed-upload-file" type="file" accept=".json,.csv,.html,.htm">'
        '<div class="row"><button type="button" class="primary" id="btn-feed-upload">Загрузить фид / HTML-страницу</button></div>'
        '<div id="feed-upload-out" class="meta"></div>'
        '<div class="row"><button type="button" id="btn-readiness-2027">Проверить готовность 2027</button>'
        '<button type="button" id="btn-wizard-oversight">Скачать журнал Art. 14</button></div>'
        '<pre id="readiness-2027-out"></pre></div>'
        '</div></section>'
        # Tab 2: Kanban & Funnel
        '<section id="panel-kanban" class="panel"><h2>Мои отклики</h2>'
        '<div id="funnel-kpis" class="kpis"></div>'
        '<div class="card mb"><div class="row">'
        '<button type="button" class="primary" id="btn-market-pulse">Динамика за 30 дней и зарплаты</button></div>'
        '<pre id="market-out"></pre></div>'
        '<div id="kanban-board" class="kanban"></div></section>'
        # Tab 3: Multi-Source Ingest
        '<section id="panel-ingest" class="panel"><h2>Добавить вакансию</h2><div class="grid">'
        '<div class="card"><h3>Вакансия с hh.ru из браузера (URL + Ctrl+C)</h3>'
        '<label for="jd-url">Ссылка hh.ru/vacancy/... (опционально)</label><input id="jd-url" placeholder="https://hh.ru/vacancy/123456789">'
        '<label for="jd-title">Должность (автоопределение, если пусто)</label><input id="jd-title" placeholder="Senior Python Backend">'
        '<label for="jd-employer">Компания (опционально)</label><input id="jd-employer" placeholder="Acme Tech">'
        '<label for="jd-area">Город</label><input id="jd-area" value="Москва">'
        '<label for="jd-format">Формат</label><select id="jd-format"><option value="remote">remote</option>'
        '<option value="hybrid">hybrid</option><option value="office">office</option></select>'
        '<label for="jd-salary">Зарплата (опционально, напр. 250-350к net)</label><input id="jd-salary" placeholder="250-350к net">'
        '<label for="jd-desc">Скопированный текст вакансии</label><textarea id="jd-desc" placeholder="Ctrl+A -> Ctrl+C со страницы вакансии hh.ru или JD с сайта..."></textarea>'
        '<label class="jd-test"><input type="checkbox" id="jd-test">В вакансии есть обязательный тест</label>'
        '<div class="row"><button type="button" class="primary" id="btn-jd-ingest">Оценить вакансию</button></div></div>'
        '<div class="card"><h3>Вставка поста из Telegram</h3>'
        '<label for="tg-channel">Канал</label><input id="tg-channel" value="@python_jobs_ru">'
        '<label for="tg-text">Текст вакансии</label><textarea id="tg-text" placeholder="Вставьте текст вакансии..."></textarea>'
        '<div class="row"><button type="button" class="primary" id="btn-tg-ingest">Разобрать и оценить</button></div></div>'
        '<div class="card"><h3>Пакетный разбор (---)</h3>'
        '<label for="batch-channel">Источник / канал</label><input id="batch-channel" value="@batch_jobs">'
        '<label for="batch-text">Несколько вакансий через строку ---</label>'
        '<textarea id="batch-text" placeholder="Вакансия 1...&#10;---&#10;Вакансия 2..."></textarea>'
        '<div class="row"><button type="button" class="primary" id="btn-batch-ingest">Разобрать пакет (A–F)</button></div></div>'
        '<div class="card"><h3>Поиск через API hh.ru (нужен разрешённый доступ)</h3>'
        '<label for="hh-query">Запрос</label><input id="hh-query" value="Python FastAPI">'
        '<label for="hh-area">area ID (1=Москва, 2=СПб)</label><input id="hh-area" value="1">'
        '<label for="hh-per-page">Вакансий за запрос</label><input id="hh-per-page" type="number" min="1" max="50" value="5">'
        '<label for="hh-hydrate">Догрузить полных карточек</label><input id="hh-hydrate" type="number" min="0" max="20" value="3">'
        '<div class="row"><button type="button" class="primary" id="btn-hh-live">Загрузить из api.hh.ru</button>'
        '<button type="button" id="btn-demo-seed-2">Учебные вакансии</button></div></div>'
        '</div><pre id="ingest-out"></pre></section>'
        # Tab 4: Twin, ATS & Recourse
        '<section id="panel-twin" class="panel"><h2>Сравнение резюме с вакансией</h2>'
        '<div class="card"><label for="twin-vac-select">Сохранённая вакансия</label><select id="twin-vac-select"></select>'
        '<label for="twin-vac-id">Или введите vacancy_id</label><input id="twin-vac-id" placeholder="id из очереди или ingest">'
        '<div class="row"><button type="button" class="primary" id="btn-run-twin">Сверить с резюме</button>'
        '</div><label for="resume-contacts">Контакты в файлах резюме, включая экспорт из очереди</label>'
        '<select id="resume-contacts"><option value="email">Только почта</option><option value="">Без контактов</option>'
        '<option value="email,phone">Почта и телефон</option><option value="email,phone,telegram">Все контакты</option></select>'
        '<div class="row"><button type="button" id="btn-open-ats">Открыть HTML</button>'
        '<button type="button" id="btn-dl-docx">Скачать DOCX (.docx)</button>'
        '<button type="button" id="btn-dl-tex">Скачать LaTeX (.tex)</button>'
        '<button type="button" id="btn-dl-jr">Скачать JSON Resume</button></div></div>'
        '<div id="resume-evidence" aria-live="polite"></div>'
        '<details><summary>Подробный расчёт и рекомендации</summary><pre id="twin-out"></pre></details></section>'
        + PREP_HTML +
        '<details class="card"><summary>Репетиция переписки с работодателем</summary><div>'
        '<label for="chat-vac-id">vacancy_id</label><input id="chat-vac-id" value="vac_chat">'
        '<label for="chat-q">Вопрос</label><input id="chat-q" placeholder="Расскажите про опыт с Docker и Python?">'
        '<div class="row"><button type="button" class="primary" id="btn-chat-draft">Подготовить черновик</button></div>'
        '<h3>Сохранённые ответы</h3>'
        '<label for="clr-q">Шаблон вопроса</label><input id="clr-q" placeholder="Готовы к гибриду?">'
        '<label for="clr-a">Ваш честный ответ</label><input id="clr-a" placeholder="Предпочитаю удалёнку, гибрид в Москве обсуждаем.">'
        '<div class="row"><button type="button" id="btn-add-clarify">Сохранить разъяснение</button></div>'
        '<div id="clarifications-list" class="grid-1"></div></div>'
        '<pre id="prep-out"></pre></details></section>'
        # Tab 6: Profile, Import & System
        + MEETINGS_HTML +
        '<section id="panel-after-apply" class="panel"><h2>После отклика (draft-only / HITL)</h2>'
        '<div class="grid">'
        '<div class="card"><h3>Story Bank (STAR+R)</h3>'
        '<label for="aa-story-q">Вопрос для адаптации истории</label>'
        '<input id="aa-story-q" placeholder="Расскажите о сложном проекте на Python">'
        '<div class="row"><button type="button" class="primary" id="btn-sb-load">Загрузить истории</button>'
        '<button type="button" id="btn-sb-adapt">Адаптировать историю</button></div></div>'
        '<div class="card"><h3>Follow-up и ответы работодателя</h3>'
        '<label for="aa-vac-id">vacancy_id</label><input id="aa-vac-id" placeholder="id отклика">'
        '<div class="row"><button type="button" class="primary" id="btn-fu-sched">График follow-up</button>'
        '<button type="button" id="btn-fu-draft">Черновик follow-up</button>'
        '<button type="button" id="btn-gj-scan">Проверить repost (advisory)</button></div>'
        '<label for="aa-reply-text">Вставить ответ работодателя (без автообновления)</label>'
        '<textarea id="aa-reply-text" placeholder="Вставьте текст письма или сообщения..."></textarea>'
        '<div class="row"><button type="button" id="btn-reply-cls">Классифицировать ответ</button></div></div>'
        '<div class="card"><h3>Offer Stage (без юрконсультации)</h3>'
        '<label for="aa-gap-desired">Желаемо net ₽</label><input id="aa-gap-desired" type="number" value="250000">'
        '<label for="aa-gap-adv">В объявлении net ₽</label><input id="aa-gap-adv" type="number" value="240000">'
        '<label for="aa-gap-offered">Предложено net ₽</label><input id="aa-gap-offered" type="number" value="220000">'
        '<div class="row"><button type="button" class="primary" id="btn-offer-gap">Рассчитать Salary Gap</button></div>'
        '<label for="aa-contract-text">Текст пунктов договора</label>'
        '<textarea id="aa-contract-text" placeholder="Вставьте пункты о компенсации, IP, неконкуренции..."></textarea>'
        '<div class="row"><button type="button" id="btn-offer-read">Разобрать пункты договора</button></div></div>'
        '</div><pre id="aa-out"></pre></section>'
        '<section id="panel-profile" class="panel"><h2>Профиль и настройки</h2>'
        '<div class="card mb"><h3>Импорт резюме</h3>'
        '<label for="imp-format">Формат</label>'
        '<select id="imp-format"><option value="auto">auto (hh.ru JSON или MD/TXT)</option>'
        '<option value="json">hh.ru JSON</option><option value="text">Markdown / TXT</option></select>'
        '<label for="imp-text">Вставьте текст или JSON. Импорт заменит текущий локальный профиль.</label>'
        '<textarea id="imp-text" placeholder="# ФИО — Python Backend Developer&#10;Город: Москва&#10;Опыт: 4 года&#10;- Разработал сервис на FastAPI..."></textarea>'
        '<div class="row"><button type="button" class="primary" id="btn-profile-preview">Сравнить с профилем</button>'
        '<button type="button" id="btn-profile-cancel">Очистить ввод</button></div>'
        '<div id="imp-out" class="mb" aria-live="polite"></div>'
        '<div class="row"><button type="button" class="primary" id="btn-import-profile" disabled>Заменить профиль</button>'
        '<button type="button" id="btn-export-csv">Скачать безопасный CSV</button>'
        '<button type="button" id="btn-export-sarif">Скачать SARIF 2.1.0</button>'
        '<button type="button" id="btn-export-backup">Скачать бэкап (.zip)</button>'
        '<button type="button" id="btn-export-oversight">Скачать журнал Art. 14</button></div>'
        '</div>'
        '<div class="card mb"><h3>Проверка маскировки контактов</h3>'
        '<label for="pp-text">Текст перед отправкой во внешнюю модель</label>'
        '<textarea id="pp-text" placeholder="Вставьте черновик письма или опыта с контактами..."></textarea>'
        '<div class="row"><button type="button" class="primary" id="btn-prompt-preview">Показать результат</button></div>'
        '<pre id="pp-out"></pre></div>'
        '<div class="card mb"><h3>Open-Core монетизация и досье консультанта</h3>'
        '<p class="note">Локальное ядро MIT всегда бесплатно. Расчёт ниже — модельная симуляция, а досье собирается локально со строгим CSP без внешних скриптов.</p>'
        '<div class="row"><button type="button" id="btn-load-monetization">Показать 7 каналов и ROI</button></div>'
        '<label for="dossier-vid">vacancy_id для white-label HTML-досье</label>'
        '<input id="dossier-vid" placeholder="например, v_demo_1">'
        '<label for="dossier-brand">Название бренда консультанта (опционально)</label>'
        '<input id="dossier-brand" placeholder="hh-agent Career Advisory">'
        '<div class="row"><button type="button" class="primary" id="btn-download-dossier">Скачать досье (.html)</button></div>'
        '<pre id="monetization-out"></pre></div>'
        '<div id="profile-view" class="grid"></div></section>'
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
        profile_path: str | Path | None = None,
        enable_mcp: bool = False,
        tool_profile: str = "full",
        llm_mode: str = "auto",
        hh_client: OfficialHHApiClient | None = None,
    ) -> None:
        self.policy = policy
        self.profile = profile
        self.db_path = str(db_path)
        self.review_dir = Path(review_dir)
        self.review_dir.mkdir(parents=True, exist_ok=True)
        self.policy_path = policy_path
        self.profile_path = Path(profile_path) if profile_path is not None else None
        self.settings = load_runtime_settings(policy_path)
        self.enable_mcp = enable_mcp
        self.tool_profile = tool_profile
        self.llm_mode = llm_mode
        self.lock = threading.RLock()
        self.mandate_authority = MandateAuthority(secrets.token_bytes(32))
        self.oauth_client = HHOAuthClient(
            HHOAuthConfig(
                client_id=self.settings.hh_client_id,
                client_secret=self.settings.hh_client_secret,
                redirect_uri=self.settings.hh_oauth_redirect_uri,
                token_path=Path(self.settings.hh_token_path),
                user_agent=self.settings.hh_user_agent,
            )
        )
        self._oauth_states: set[str] = set()
        if hh_client is not None:
            self.hh_client = hh_client
        else:
            self.hh_client = OfficialHHApiClient(
                access_token=self.settings.hh_access_token,
                hh_user_agent=self.settings.hh_user_agent,
                token_refresher=lambda: self.oauth_client.get_valid_access_token(
                    env_token=self.settings.hh_access_token
                )[0],
            )
        self.inbox: VacancyInbox | None = None
        self.backups: DailyBackups | None = None
        self.autopilot = AutopilotController(
            db_path=self.db_path,
            review_dir=self.review_dir,
            get_policy=lambda: self.policy,
            get_profile=lambda: self.profile,
            get_settings=lambda: self.settings,
            get_hh_client=lambda: self.hh_client,
            mandate_authority=self.mandate_authority,
            shared_lock=self.lock,
            oauth_client=self.oauth_client,
            llm_mode=self.llm_mode,
        )
        self.mcp_registry = MCPToolRegistry(policy=policy, profile=profile, db_path=self.db_path, tool_profile=self.tool_profile)
        self.csrf_token = secrets.token_hex(24)
        self._import_key = secrets.token_bytes(32)
        self._profile_file_revision = file_revision(self.profile_path) if self.profile_path else None

    def import_profile(self, body: dict[str, Any], *, preview: bool) -> dict[str, Any]:
        """Подтверждение действительно только для просмотренного ввода и текущей версии."""
        raw = body.get("raw_text")
        fmt = body.get("format", "auto")
        candidate = body.get("candidate_id", "cand_local_001")
        persist = body.get("persist", True)
        if not isinstance(raw, str) or not isinstance(fmt, str) or not isinstance(persist, bool):
            raise ValueError("Проверьте формат резюме и режим сохранения")
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("Нужен идентификатор профиля")
        raw, fmt, candidate = raw.strip(), fmt.strip().lower(), candidate.strip()
        payload = json.dumps([raw, fmt, candidate, persist], ensure_ascii=False).encode("utf-8")
        with self.lock:
            revision = hmac.digest(self._import_key, payload, "sha256").hex()
            confirmation = body.get("revision")
            if not preview and (not isinstance(confirmation, str) or not safe_equal_str(confirmation, revision)):
                raise DraftChangedError("Сначала сравните текущий профиль с новым резюме.")
            target = self.profile_path if persist else None
            if target and file_revision(target) != self._profile_file_revision:
                raise DraftChangedError("Файл профиля изменился вне панели. Перезапустите сервер и повторите сравнение.")
            proposed = import_resume_text_to_profile(raw, fmt=fmt, candidate_id=candidate)
            if preview:
                return {
                    "comparison": compare_profiles(self.profile, proposed),
                    "revision": revision, "will_persist": target is not None,
                }
            registry = MCPToolRegistry(policy=self.policy, profile=proposed, db_path=self.db_path, tool_profile=self.tool_profile)
            if target:
                save_profile_json(proposed, target, expected_revision=self._profile_file_revision)
                self._profile_file_revision = file_revision(target)
            self.profile = proposed
            self.mcp_registry = registry
            self._import_key = secrets.token_bytes(32)
            return {
                "city": proposed.city, "total_years_experience": proposed.total_years_experience,
                "slots_count": len(proposed.resume_slots), "facts_count": len(proposed.evidence_facts),
                "persisted_path": target.name if target else None,
            }

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self.lock:
            return list_profile_snapshots(self.profile_path) if self.profile_path else []

    def merge_profile(self, body: dict[str, Any], *, preview: bool) -> dict[str, Any]:
        """Атомарное слияние нового резюме (или списка sources) с текущим профилем через ревизию."""
        include_current = body.get("include_current", True)
        persist = body.get("persist", True)
        candidate = body.get("candidate_id", "cand_local_001")
        if not isinstance(include_current, bool) or not isinstance(persist, bool):
            raise ValueError("Параметры include_current и persist должны быть логическими.")
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("Нужен идентификатор профиля.")
        candidate = candidate.strip()

        raw_sources = body.get("sources")
        parsed_inputs: list[tuple[str, str]] = []
        if isinstance(raw_sources, list) and raw_sources:
            for item in raw_sources:
                if not isinstance(item, dict):
                    raise ValueError("Каждый элемент sources должен быть объектом.")
                r_txt = item.get("raw_text")
                r_fmt = item.get("format", "auto")
                if not isinstance(r_txt, str) or not r_txt.strip() or not isinstance(r_fmt, str):
                    raise ValueError("Укажите непустой raw_text и format для каждого резюме.")
                parsed_inputs.append((r_txt.strip(), r_fmt.strip().lower()))
        else:
            r_txt = body.get("raw_text")
            r_fmt = body.get("format", "auto")
            if not isinstance(r_txt, str) or not r_txt.strip() or not isinstance(r_fmt, str):
                raise ValueError("Передайте raw_text или непустой список sources для объединения.")
            parsed_inputs.append((r_txt.strip(), r_fmt.strip().lower()))

        if not include_current and len(parsed_inputs) < 2:
            raise ValueError("Без include_current передайте минимум два резюме в sources.")

        payload = json.dumps(["merge", parsed_inputs, include_current, candidate, persist], ensure_ascii=False).encode("utf-8")
        with self.lock:
            revision = hmac.digest(self._import_key, payload, "sha256").hex()
            confirmation = body.get("revision")
            if not preview and (not isinstance(confirmation, str) or not safe_equal_str(confirmation, revision)):
                raise DraftChangedError("Сначала выполните предварительный просмотр слияния (merge-preview).")
            target = self.profile_path if persist else None
            if target and file_revision(target) != self._profile_file_revision:
                raise DraftChangedError("Файл профиля изменился вне панели. Перезапустите сервер и повторите сравнение.")
            imported = [
                import_resume_text_to_profile(txt, fmt=fmt, candidate_id=candidate)
                for txt, fmt in parsed_inputs
            ]
            to_merge = [self.profile, *imported] if include_current else imported
            merge_res = merge_candidate_profiles(to_merge, candidate_id=candidate)
            if preview:
                return {
                    "merge_summary": merge_res.summary_dict(),
                    "comparison": compare_profiles(self.profile, merge_res.merged_profile),
                    "revision": revision,
                    "will_persist": target is not None,
                }
            merged = merge_res.merged_profile
            registry = MCPToolRegistry(policy=self.policy, profile=merged, db_path=self.db_path, tool_profile=self.tool_profile)
            if target:
                save_profile_json(merged, target, expected_revision=self._profile_file_revision)
                self._profile_file_revision = file_revision(target)
            self.profile = merged
            self.mcp_registry = registry
            self._import_key = secrets.token_bytes(32)
            return {
                "merge_summary": merge_res.summary_dict(),
                "slots_count": len(merged.resume_slots),
                "facts_count": len(merged.evidence_facts),
                "persisted_path": target.name if target else None,
            }

    def rollback_profile(self, snapshot_id: str) -> dict[str, Any]:
        with self.lock:
            if self.profile_path is None:
                raise ValueError("Путь файла профиля не настроен для отката.")
            info = rollback_profile_snapshot(
                self.profile_path, snapshot_id, expected_revision=self._profile_file_revision,
            )
            restored = load_candidate_profile(self.profile_path)
            self.profile = restored
            self.mcp_registry = MCPToolRegistry(policy=self.policy, profile=restored, db_path=self.db_path, tool_profile=self.tool_profile)
            self._profile_file_revision = file_revision(self.profile_path)
            self._import_key = secrets.token_bytes(32)
            return info

    def _ingest_local(self, vacancy: Vacancy) -> str:
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            saved = repo.get_vacancy(vacancy.vacancy_id)
            if (saved is not None and dataclasses.replace(vacancy, published_at=saved.published_at) == saved
                    and repo.get_application(vacancy.vacancy_id) is not None):
                return "duplicate"
            pipeline = self._build_pipeline(repo, local_only=True)
            pipeline.process_vacancy(vacancy, self.profile)
            return "processed"

    def _reconcile_inbox(self, updates: list[tuple[Vacancy, bool]]) -> None:
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            reconcile_inbox_updates(repo, updates)

    def start_inbox(self, directory: Path) -> None:
        if self.inbox is not None:
            raise ValueError("Папка уже подключена")
        self.inbox = VacancyInbox(
            directory, self._ingest_local, profile_ready=self._profile_ready, reconcile=self._reconcile_inbox,
        )
        self.inbox.start()

    def _profile_ready(self) -> bool:
        return self.profile_path is not None and self.profile_path.is_file()

    def start_daily_backups(self, directory: Path) -> None:
        if self.backups is not None:
            raise ValueError("Ежедневное копирование уже запущено")

        def create(target: Path) -> bool:
            with self.lock:
                if not self._profile_ready() or not Path(self.db_path).is_file():
                    return False
                result = export_workspace_backup(self.db_path, target, profile_path=self.profile_path)
                return "candidate_profile.json" in result["files"]

        self.backups = DailyBackups(directory, create)
        self.backups.start()

    def _build_pipeline(self, repo: SQLiteStateRepository, *, demo: bool = False, local_only: bool = False) -> ApplicationPipeline:
        policy = self.policy
        if local_only:
            policy = dataclasses.replace(
                policy, mode=ExecutionMode.APPROVAL, auto_apply_enabled=False, enable_real_apply=False,
            )
        mode = "heuristic" if demo or local_only else self.llm_mode
        llm = build_llm_provider(policy, self.settings, cache_repo=repo, provider_mode=mode)
        linter = AntiSlopLinter(policy)
        cooldown = ChallengeCooldown()
        pacer = PacingController(
            PacingProfile(
                base_delay=policy.pacing_base_delay,
                long_pause_chance=policy.pacing_long_pause_chance,
                long_pause=policy.pacing_long_pause,
                micro_rest_every=policy.pacing_micro_rest_every,
                micro_rest=policy.pacing_micro_rest,
                rest_after_applies=policy.pacing_rest_after_applies,
                rest_seconds=policy.pacing_rest_seconds,
            ),
            cooldown=cooldown,
        )
        initial = repo.counted_timestamps_since(utc_now() - timedelta(days=1))
        return ApplicationPipeline(
            policy=policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(self.review_dir),
            tier0_filter=Tier0Filter(policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
            judge=MirrorHHJudge(llm, policy),
            cover_letter_gen=CoverLetterGenerator(llm, linter),
            circuit_breaker=CircuitBreaker(
                failure_threshold=policy.breaker_failure_threshold,
                reset_after_sec=policy.breaker_reset_after_sec,
            ),
            challenge_cooldown=cooldown,
            daily_limiter=RollingDailyLimiter(policy.max_daily_applications, initial=initial),
            batch_limiter=BatchLimiter(policy.batch_size),
            work_window=WorkWindow(policy.work_window_start_hour, policy.work_window_end_hour),
            pacer=pacer,
            bandit_router=ThompsonSamplingRouter(),
            mandate_authority=self.mandate_authority,
            enable_notary_gate=True,
        )

    def get_state(self) -> dict[str, Any]:
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            records = repo.list_applications()
            vacs = repo.list_vacancies(limit=100)
            funnel = repo.get_funnel_stats()
            chain_ok, chain_detail, _, merkle_root, tree_size = repo.verify_audit_and_merkle()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            clarifications = repo.list_clarifications()
            bandit_arms = repo.bandit_get_arms()
            review_items: list[dict[str, Any]] = []
            inspect_draft = batch_reviewer(self.profile)
            vac_map = {v.vacancy_id: v for v in vacs}
            for rec in records:
                if rec.state in {
                    ApplicationState.AWAITING_APPROVAL,
                    ApplicationState.APPROVED,
                    ApplicationState.PAUSED_HUMAN_ACTION,
                }:
                    vac = vac_map.get(rec.vacancy_id) or repo.get_vacancy(rec.vacancy_id)
                    review_items.append(
                        {
                            "vacancy_id": rec.vacancy_id,
                            "employer_id": rec.employer_id,
                            "employer_name": vac.employer_name if vac else None,
                            "title": vac.title if vac else None,
                            "hh_url": vac.hh_url if vac else None,
                            "state": rec.state.value,
                            "resume_id": rec.resume_id,
                            "letter_style": rec.letter_style,
                            "tier1_score": rec.tier1_score,
                            "judge_score": rec.judge_score,
                            "cover_letter": rec.cover_letter,
                            "review": inspect_draft(rec),
                            "approval_revision": approval_revision(rec) if rec.state is ApplicationState.APPROVED else None,
                            "pause_reason": rec.pause_reason,
                            "funnel_stage": describe_card_funnel_stage(rec, vacancy=vac),
                            "clarification": _clarification(rec.report_json, rec.pause_reason),
                            "requirement_text": vac.description if vac and rec.pause_reason == "NO_CRITERIA" else None,
                        }
                    )
        kanban_board = KanbanTrackerEngine().build_board(records)
        sched = ResumeFreshnessScheduler()
        findings = UnifiedProfileAuditor(sched).audit(self.profile)
        diagnostics = FunnelDiagnosticsEngine().diagnose(funnel.get("by_state", {}))
        return {
            "version": __version__,
            "db_name": Path(self.db_path).name,
            "mcp_enabled": self.enable_mcp,
            "profile_meta": {
                "city": self.profile.city,
                "total_years_experience": self.profile.total_years_experience,
                "slots_count": len(self.profile.resume_slots),
                "facts_count": len(self.profile.evidence_facts),
                "persisted_path": self.profile_path.name if self.profile_path else None,
            },
            "vacancies": [
                {
                    "vacancy_id": v.vacancy_id,
                    "title": v.title,
                    "employer_name": v.employer_name,
                    "area": v.area,
                    "work_format": v.work_format,
                }
                for v in vacs
            ],
            "clarifications_count": sum(1 for c in clarifications if c.get("active")),
            "bandit_arms": [dataclasses.asdict(a) for a in bandit_arms],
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
            "oauth": self.oauth_client.status(env_token=self.settings.hh_access_token),
            "autopilot": self.autopilot.status(),
            "inbox": self.inbox.status() if self.inbox else None,
        }

    def upload_resume_file(
        self,
        *,
        filename: str,
        content_b64: str,
        candidate_id: str = "cand_local_001",
        persist: bool = True,
    ) -> dict[str, Any]:
        """Безопасная загрузка файла резюме (.docx/.txt/.md/.json) из браузера с автоснимком отката."""
        suffix = Path(filename or "resume.txt").suffix.lower()
        if suffix not in {".docx", ".txt", ".md", ".json"}:
            raise ValueError("Поддерживаются только файлы .docx, .txt, .md и .json")
        try:
            raw_bytes = base64.b64decode(content_b64.encode("ascii"), validate=True)
        except Exception as exc:
            raise ValueError("Некорректное содержимое base64 файла") from exc
        if not raw_bytes or len(raw_bytes) > 4 * 1024 * 1024:
            raise ValueError("Файл пуст или превышает допустимый размер 4 МиБ")
        with tempfile.TemporaryDirectory(prefix="hh-upload-") as tmp:
            tmp_file = Path(tmp) / f"upload{suffix}"
            tmp_file.write_bytes(raw_bytes)
            imported = import_resume_to_profile(tmp_file, candidate_id=candidate_id)
        with self.lock:
            saved_path: str | None = None
            if persist and self.profile_path is not None:
                save_profile_json(imported, self.profile_path, expected_revision=self._profile_file_revision)
                self._profile_file_revision = file_revision(self.profile_path)
                saved_path = str(self.profile_path)
            self.profile = imported
            self.mcp_registry.profile = imported
        return {
            "imported": True,
            "filename": Path(filename).name,
            "slots_count": len(imported.resume_slots),
            "facts_count": len(imported.evidence_facts),
            "persisted_to": saved_path,
        }

    def get_readiness_2027(self) -> dict[str, Any]:
        """Обезличенная сводка готовности к 2027 году (МРОТ, пивот API, 243-ФЗ, Art. 14, пробелы скрининга)."""
        ref = utc_now()
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            vacs = repo.list_vacancies(limit=200)
            records = repo.list_applications()
            events = repo.list_merkle_events()
            merkle_root, _ = build_journal_merkle(events)
            tree_size = len(events)
            prof_snap = self.profile
            pol_snap = self.policy
            has_oauth = bool(self.hh_client.access_token or self.settings.hh_access_token)
            eff_base_url = None if self.llm_mode == "heuristic" else self.settings.llm_base_url
            eff_model = "local_heuristic" if self.llm_mode == "heuristic" else self.settings.llm_model
        mrot_rub, mrot_year = mrot_info_for_date(ref.date())
        api_advisory = hh_api_access_advisory(has_oauth_token=has_oauth, as_of=ref.date())
        model_prov = classify_model_provenance(
            eff_base_url,
            eff_model,
            ru_cloud_only=pol_snap.ru_cloud_only,
        )
        sector_arb = compute_sector_arbitrage(vacs, min_cell=3, as_of=ref)
        oversight = build_human_oversight_log(events, merkle_root_hex=merkle_root)
        vac_map = {v.vacancy_id: v for v in vacs}
        gap_items: list[dict[str, Any]] = []
        for rec in records:
            if rec.state not in {ApplicationState.AWAITING_APPROVAL, ApplicationState.PAUSED_HUMAN_ACTION}:
                continue
            vac = vac_map.get(rec.vacancy_id)
            if vac is None:
                continue
            gap = build_screening_gap_report(vac, prof_snap, policy=pol_snap)
            gap_items.append(
                {
                    "vacancy_id": rec.vacancy_id,
                    "state": rec.state.value,
                    "backed_count": int(gap["backed_count"]),
                    "partial_count": int(gap["partial_count"]),
                    "unanswerable_count": int(gap["unanswerable_count"]),
                }
            )
            if len(gap_items) >= 25:
                break
        return {
            "schema_version": "hh-agent-readiness-2027/v1",
            "version": __version__,
            "zero_pii": True,
            "as_of_utc": ref.isoformat(),
            "mrot": {
                "year": mrot_year,
                "gross_rub": mrot_rub,
                "is_2027_rate": mrot_year >= 2027,
            },
            "hh_api_pivot": api_advisory,
            "model_provenance": model_prov,
            "sector_arbitrage": sector_arb,
            "oversight_summary": {
                "summary": oversight["summary"],
                "merkle_tree_size": tree_size,
                "merkle_root_sha256": merkle_root,
                "log_sha256": oversight["log_sha256"],
                "zero_pii": True,
            },
            "screening_gaps": {
                "checked_cards": len(gap_items),
                "cards_with_gaps": sum(1 for item in gap_items if item["unanswerable_count"] > 0),
                "items": gap_items,
            },
        }

    def export_oversight_log(self) -> dict[str, Any]:
        """Экспорт обезличенного журнала человеческого контроля (ориентир EU AI Act Art. 14)."""
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            events = repo.list_merkle_events()
        merkle_root, _ = build_journal_merkle(events)
        return build_human_oversight_log(events, merkle_root_hex=merkle_root)

    def ingest_career_feed_upload(
        self,
        *,
        filename: str,
        content_b64: str,
        max_age_days: int = 30,
    ) -> dict[str, Any]:
        """Безопасный импорт локального фида (.json/.csv) или HTML-вакансии (.html/.htm) без автоотправки."""
        suffix = Path(filename or "feed.json").suffix.lower()
        if suffix not in {".json", ".csv", ".html", ".htm"}:
            raise ValueError("Поддерживаются только файлы .json, .csv, .html и .htm")
        if not isinstance(max_age_days, int) or isinstance(max_age_days, bool) or not 1 <= max_age_days <= 365:
            raise ValueError("max_age_days должен быть целым числом от 1 до 365")
        try:
            raw_bytes = base64.b64decode(content_b64.encode("ascii"), validate=True)
        except Exception as exc:
            raise ValueError("Некорректное содержимое base64 файла") from exc
        if not raw_bytes or len(raw_bytes) > _MAX_FEED_UPLOAD_BYTES or b"\x00" in raw_bytes:
            raise ValueError("Файл фида пуст, содержит NUL-байты или превышает лимит 4 МиБ")

        safe_name = Path(filename).name
        if suffix in {".json", ".csv"}:
            with tempfile.TemporaryDirectory(prefix="hh-feed-upload-") as tmp:
                tmp_file = Path(tmp) / f"feed{suffix}"
                tmp_file.write_bytes(raw_bytes)
                with self.lock, SQLiteStateRepository(self.db_path) as repo:
                    report = import_career_feed(tmp_file, repository=repo, max_age_days=max_age_days)
                    ids = dict.fromkeys((*report.created_ids, *report.updated_ids, *report.matched_unchanged_ids))
                    states = repo.open_vacancy_states(list(ids))
                    pending = [vid for vid in ids if vid in states and states[vid] is None]
                    target_ids = pending[:_MAX_WEB_FEED_PROCESS]
                    pipeline = self._build_pipeline(repo, local_only=True)
                    processed: list[dict[str, Any]] = []
                    for vid in target_ids:
                        vac = repo.get_vacancy(vid)
                        if vac is None or vac.archived:
                            continue
                        res = pipeline.process_vacancy(vac, self.profile)
                        processed.append(
                            {
                                "vacancy_id": res.vacancy_id,
                                "title": res.title,
                                "state": res.state.value,
                                "reason": res.reason,
                                "judge_score": res.judge_score,
                            }
                        )
                    final_states = repo.open_vacancy_states(list(ids))
            return {
                "imported_kind": "career_feed",
                "remaining_count": sum(state is None for state in final_states.values()),
                "review_count": sum(state is ApplicationState.PAUSED_HUMAN_ACTION for state in final_states.values()),
                "filename": safe_name,
                "hitl_enforced": True,
                "source_origin": report.source_origin,
                "total_rows": report.total_rows,
                "created_ids": list(report.created_ids),
                "updated_ids": list(report.updated_ids),
                "matched_unchanged_ids": list(report.matched_unchanged_ids),
                "closed_removed_ids": list(report.closed_removed_ids),
                "stale_removed_ids": list(report.stale_removed_ids),
                "invalid_rows": report.invalid_rows,
                "processed": processed,
            }

        raw_text = raw_bytes.decode("utf-8", errors="replace")
        parsed = parse_hh_jobposting_html(raw_text)
        vac = parsed["vacancy"]
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            res = self._build_pipeline(repo, local_only=True).process_vacancy(vac, self.profile)
        return {
            "imported_kind": "hh_html",
            "filename": safe_name,
            "hitl_enforced": True,
            "status": parsed["status"],
            "is_open": parsed["is_open"],
            "valid_through": parsed["valid_through"],
            "processed": [
                {
                    "vacancy_id": res.vacancy_id,
                    "title": res.title,
                    "state": res.state.value,
                    "reason": res.reason,
                    "judge_score": res.judge_score,
                }
            ],
        }


_HH_VAC_URL_RE: Final = re.compile(r"https?://(?:[a-z]+\.)?hh\.ru/vacancy/(\d+)", re.IGNORECASE)
_RESUME_EXTS: Final = frozenset({"tex", "json", "html", "docx"})


def _match_application_bundle_route(path: str) -> str | None:
    prefix = "/api/applications/"
    suffix = "/bundle"
    if path.startswith(prefix) and path.endswith(suffix) and len(path) > len(prefix) + len(suffix):
        return path[len(prefix) : -len(suffix)]
    return None


def _match_ats_verify_route(path: str) -> str | None:
    prefix = "/api/ats-verify/"
    if path.startswith(prefix) and len(path) > len(prefix):
        return path[len(prefix) :]
    return None


def _match_resume_export_route(path: str) -> tuple[str, str] | None:
    prefix = "/api/resume-"
    if not path.startswith(prefix):
        return None
    ext, sep, vid = path[len(prefix) :].partition("/")
    if sep and ext in _RESUME_EXTS and vid:
        return ext, vid
    return None


def _clarification(raw: str | None, reason: str | None) -> list[dict[str, str]]:
    if reason != "QUALIFICATION_UNKNOWN" or not raw:
        return []
    try:
        report = json.loads(raw)
        questions = {g["criterion_id"]: g["likely_question"] for g in report["proactive_chat_gaps"]}
        return [
            {"quote": ev.get("vacancy_quote") or ev["criterion_text"], "question": questions[ev["criterion_id"]]}
            for ev in report["evaluations"] if ev["is_mandatory"] and ev["verdict"] == "unknown"
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def _build_jd_vacancy(body: dict[str, Any]) -> Vacancy:
    title = str(body.get("title") or "").strip()
    employer_name = str(body.get("employer_name") or "").strip()
    area = str(body.get("area") or "").strip()
    work_format = str(body.get("work_format") or "").strip().lower()
    desc = str(body.get("description") or body.get("raw_text") or "").strip()
    url_raw = str(body.get("url") or body.get("hh_url") or "").strip()
    salary_text = str(body.get("salary_text") or "").strip()
    if not desc:
        raise ValueError("title and description are required")

    combined_for_parse = "\n".join(p for p in (title, salary_text, desc) if p)
    result = TelegramVacancyParser().parse_raw_post(combined_for_parse, channel="browser_hh")
    parsed = result.vacancy
    if not isinstance(body.get("has_test", False), bool):
        raise ValueError("Уточните, есть ли у вакансии тестовое задание.")
    if url_raw and (urlsplit(url_raw).scheme not in {"https", "http"} or not urlsplit(url_raw).hostname):
        raise ValueError("Укажите полную ссылку на вакансию или оставьте поле пустым.")
    has_test = parsed.has_test or bool(body.get("has_test"))
    if result.source == "hh_html_jsonld":
        external = url_raw and not _HH_VAC_URL_RE.fullmatch(url_raw.split("?")[0].split("#")[0].rstrip("/"))
        return dataclasses.replace(parsed, has_test=has_test, response_url=url_raw if external else None)
    if not title:
        title = parsed.title
    if not employer_name:
        employer_name = parsed.employer_name if parsed.employer_name != "browser_hh" else "Не указан"
    if not area:
        area = parsed.area or "Москва"
    if work_format not in {"remote", "hybrid", "office", "field"}:
        work_format = parsed.work_format

    hh_match = (_HH_VAC_URL_RE.fullmatch(url_raw.split("?")[0].split("#")[0].rstrip("/"))
                if url_raw else _HH_VAC_URL_RE.search(desc))
    if hh_match:
        vid = safe_slug(hh_match.group(1), "vacancy_id")
        resp_url: str | None = None
    else:
        digest = hashlib.sha256(f"{title}|{employer_name}|{desc}".encode()).hexdigest()
        vid = safe_slug(f"jd_{digest[:12]}", "vacancy_id")
        resp_url = url_raw or None

    emp_digest = hashlib.sha256(employer_name.casefold().encode()).hexdigest()[:10]
    emp_id = safe_slug(f"emp_jd_{emp_digest}", "employer_id")

    raw_skills = body.get("key_skills")
    if isinstance(raw_skills, list) and any(str(s).strip() for s in raw_skills):
        skills = tuple(str(s).strip() for s in raw_skills if str(s).strip())
    else:
        skills = tuple(sorted(extract_positive_tech_terms(f"{title}\n{desc}", PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)))

    sal_from_raw = body.get("salary_from")
    sal_to_raw = body.get("salary_to")
    if sal_from_raw is not None or sal_to_raw is not None:
        salary: SalaryRange | None = SalaryRange(
            from_amount=int(sal_from_raw) if sal_from_raw not in (None, "") else None,
            to_amount=int(sal_to_raw) if sal_to_raw not in (None, "") else None,
            currency=str(body.get("salary_currency") or "RUR").upper(),
            gross=bool(body.get("salary_gross", False)),
        )
    else:
        salary = parsed.salary

    return Vacancy(
        vacancy_id=vid,
        employer_id=emp_id,
        employer_name=employer_name,
        title=title,
        area=area,
        work_format=work_format,
        professional_role=title,
        key_skills=skills,
        description=desc,
        published_at=utc_now(),
        salary=salary,
        response_url=resp_url,
        has_test=has_test,
    )


def _make_handler(
    runtime: _DashboardRuntime,
    *,
    auth_token: str | None,
    allowed_origins: tuple[str, ...],
    allowed_hosts: tuple[str, ...],
    mcp_sessions: set[str],
) -> type[BaseHTTPRequestHandler]:
    class _WebHandler(AgentHTTPHandler):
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
                    safe_k, safe_v = sanitize_http_header(k, v)
                    self.send_header(
                        safe_k.replace("\r", "").replace("\n", ""),
                        safe_v.replace("\r", "").replace("\n", ""),
                    )
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
            self._send_bytes(status, raw, "application/json; charset=utf-8", extra_headers)

        def _check_host(self) -> bool:
            if is_host_allowed(self.headers.get("Host"), allowed_hosts):
                return True
            self._send_json(421, {"error": "Misdirected Request"})
            return False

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
            if safe_equal_str(header, f"Bearer {auth_token}"):
                return True
            self._send_json(401, {"error": "Unauthorized"}, {"WWW-Authenticate": "Bearer"})
            return False

        def _check_csrf(self) -> bool:
            token = self.headers.get("X-HH-Agent-CSRF") or ""
            if safe_equal_str(token, runtime.csrf_token):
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

        def _agent_settings(self, *, preview: bool) -> dict[str, Any]:
            addr = self.server.server_address
            if not isinstance(addr, tuple) or not is_loopback_host(str(addr[0])):
                return {
                    "host_setup_required": True,
                    "command": "hh-agent connect-agents --url http://127.0.0.1:8787/mcp --env-file .env",
                    "note": "Для Docker выполните команду на хосте из папки проекта. Для VPS укажите свой HTTPS URL.",
                }
            return connect_all_agents(
                mcp_url=f"http://127.0.0.1:{int(addr[1])}/mcp", workspace_root=Path.cwd(),
                dry_run=preview, verify_live=not preview,
            )

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "server": "hh-agent-web",
                        "version": __version__,
                        "mcp_enabled": runtime.enable_mcp,
                        "auth_required": bool(auth_token),
                        "read_only_mcp": True,
                    },
                )
                return
            if path == "/mcp" and runtime.enable_mcp:
                self._send_json(405, {"error": "Method Not Allowed"}, {"Allow": "POST, DELETE"})
                return
            if path == "/":
                page = _render_dashboard_html(
                    runtime.csrf_token, mcp_enabled=runtime.enable_mcp,
                    automatic_submission=AutopilotController.automatic_submission_configured(runtime.policy),
                )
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
            if path.startswith("/api/applications/") and path.endswith("/history"):
                if not self._check_origin() or not self._check_auth():
                    return
                vid = unquote(path[len("/api/applications/") : -len("/history")]).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    if not vid or repo.get_application(vid) is None:
                        self._send_json(404, {"error": "Карточка не найдена."})
                        return
                    self._send_json(200, repo.vacancy_history(vid))
                return
            if path == "/api/state":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.get_state())
                return
            if path == "/api/clarifications":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    items = repo.list_clarifications()
                self._send_json(200, {"items": items})
                return
            if path == "/api/export/csv":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, tempfile.TemporaryDirectory() as tmp_dir, SQLiteStateRepository(runtime.db_path) as repo:
                    csv_path = Path(tmp_dir) / "funnel.csv"
                    repo.export_funnel_csv(csv_path)
                    csv_bytes = csv_path.read_bytes()
                self._send_bytes(
                    200,
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="hh_agent_funnel.csv"'},
                )
                return
            if path == "/api/export/sarif":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    funnel = repo.get_funnel_stats()
                findings = UnifiedProfileAuditor(ResumeFreshnessScheduler()).audit(runtime.profile)
                diagnostics = FunnelDiagnosticsEngine().diagnose(funnel.get("by_state", {}))
                sarif_text = render_sarif_json(
                    profile_findings=findings,
                    diagnostics=diagnostics,
                    tool_version=__version__,
                )
                self._send_bytes(
                    200,
                    sarif_text.encode("utf-8"),
                    "application/sarif+json; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="hh_agent_audit.sarif.json"'},
                )
                return
            if path == "/api/market-pulse":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vacs = repo.list_vacancies(limit=100)
                    records = repo.list_applications()
                target = next((s.desired_salary_rub for s in runtime.profile.resume_slots if s.desired_salary_rub), None)
                resp_pairs = [
                    (r.submitted_at or r.created_at, r.updated_at if r.state in {ApplicationState.VIEWED, ApplicationState.CHAT_AI_FOLLOWUP, ApplicationState.INVITED, ApplicationState.REJECTED} else None)
                    for r in records
                    if r.submitted_at is not None
                ]
                self._send_json(
                    200,
                    {
                        "salary_quartiles": compute_salary_quartiles(vacs, candidate_target_rub=target),
                        "funnel_pulse": compute_funnel_pulse(records, days=30),
                        "employer_responsiveness": compute_employer_responsiveness(resp_pairs),
                    },
                )
                return
            if path == "/api/workspace/backup":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, tempfile.TemporaryDirectory(prefix="hh-web-bk-") as tmp_dir:
                    out_zip = Path(tmp_dir) / "hh_agent_backup.zip"
                    export_workspace_backup(runtime.db_path, out_zip, profile_path=runtime.profile_path)
                    zip_bytes = out_zip.read_bytes()
                self._send_bytes(
                    200,
                    zip_bytes,
                    "application/zip",
                    {
                        "Content-Disposition": 'attachment; filename="hh_agent_backup.zip"',
                        "Cache-Control": "no-store",
                    },
                )
                return
            if path == "/api/readiness-2027":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.get_readiness_2027(), {"Cache-Control": "no-store"})
                return
            if path == "/api/export/oversight-log":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(
                    200,
                    runtime.export_oversight_log(),
                    {
                        "Cache-Control": "no-store",
                        "Content-Disposition": 'attachment; filename="hh_agent_oversight_log.json"',
                    },
                )
                return
            if path == "/api/monetization/overview":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, build_monetization_overview(), {"Cache-Control": "no-store"})
                return
            if path.startswith("/api/consultant-dossier/"):
                if not self._check_origin() or not self._check_auth():
                    return
                vid = unquote(path[len("/api/consultant-dossier/") :]).strip()
                if not vid:
                    self._send_json(400, {"error": "vacancy_id is required"})
                    return
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=False)
                brand = str((params.get("brand") or ["hh-agent Career Advisory"])[0]).strip()[:80]
                note = str((params.get("note") or [""])[0]).strip()[:400]
                preview = (params.get("preview") or ["0"])[0] == "1"
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    prof_snap = runtime.profile
                if vac is None:
                    self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                    return
                doc_html, _meta = build_consultant_client_dossier_html(
                    vac,
                    prof_snap,
                    brand_name=brand or "hh-agent Career Advisory",
                    consultant_note=note,
                )
                disp = "inline" if preview else f'attachment; filename="dossier_{safe_slug(vid, "id")}.html"'
                self._send_bytes(
                    200,
                    doc_html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    {
                        "Content-Security-Policy": DOSSIER_CSP,
                        "Content-Disposition": disp,
                        "Cache-Control": "no-store",
                    },
                )
                return
            bundle_vid = _match_application_bundle_route(path)
            if bundle_vid is not None:
                if not self._check_origin() or not self._check_auth():
                    return
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                channels = params["channels"][0].split(",") if "channels" in params else None
                vid = unquote(bundle_vid).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    rec = repo.get_application(vid)
                    profile = runtime.profile
                if vac is None or rec is None:
                    self._send_json(404, {"error": f"Application not found: {vid}"})
                    return
                try:
                    zip_bytes, _ = build_application_submission_bundle(rec, vac, profile, contact_channels=channels)
                except DraftChangedError as exc:
                    self._send_json(409, {"error": str(exc)})
                    return
                filename = f"bundle_{safe_slug(vid, 'id')}.zip"
                self._send_bytes(
                    200,
                    zip_bytes,
                    "application/zip",
                    {
                        "Content-Disposition": f'attachment; filename="{filename}"',
                        "Cache-Control": "no-store",
                    },
                )
                return
            if path == "/api/profile/snapshots":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, {"snapshots": runtime.list_snapshots()}, {"Cache-Control": "no-store"})
                return
            ats_ver_vid = _match_ats_verify_route(path)
            if ats_ver_vid is not None:
                if not self._check_origin() or not self._check_auth():
                    return
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                channels = [c for c in params["channels"][0].split(",") if c] if "channels" in params else None
                vid = unquote(ats_ver_vid).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    prof_snap = runtime.profile
                if vac is None:
                    self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                    return
                pkg = ZeroFabricationResumeAdapter().adapt(vac, prof_snap, contact_channels=channels)
                self._send_json(
                    200,
                    verify_ats_roundtrip(pkg, prof_snap, contact_channels=channels),
                    {"Cache-Control": "no-store"},
                )
                return
            if path == "/api/story-bank":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    records = repo.list_applications()
                    prof_snap = runtime.profile
                bank = StoryBank()
                bank.extract_from_applications(records, prof_snap, require_verified=False)
                self._send_json(
                    200,
                    {"stories": [s.to_dict() for s in bank.stories], "draft_only": True},
                    {"Cache-Control": "no-store"},
                )
                return
            if path == "/api/ghost-jobs/scan":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vacs = repo.list_vacancies(limit=500)
                now = utc_now()
                reports = [detect_repost(v, vacs, now=now).to_dict() for v in vacs]
                self._send_json(
                    200,
                    {
                        "scanned": len(reports),
                        "flagged": sum(1 for r in reports if r["advisory_flags"]),
                        "advisory_only": True,
                        "reports": reports,
                    },
                    {"Cache-Control": "no-store"},
                )
                return
            if path == "/api/hh/oauth/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.oauth_client.status(env_token=runtime.settings.hh_access_token))
                return
            if path == "/api/hh/oauth/start":
                if not self._check_origin() or not self._check_auth():
                    return
                if not runtime.oauth_client.config.is_configured:
                    self._send_json(
                        400,
                        {
                            "error": (
                                "OAuth 2.0 не настроен: укажите HH_CLIENT_ID и HH_CLIENT_SECRET в локальном .env "
                                "(или используйте ручной ввод вакансий / Telegram)."
                            )
                        },
                    )
                    return
                state = runtime.oauth_client.issue_state()
                with runtime.lock:
                    runtime._oauth_states.add(state)
                self._send_json(
                    200,
                    {
                        "authorize_url": runtime.oauth_client.build_authorize_url(state),
                        "redirect_uri": runtime.oauth_client.config.redirect_uri,
                    },
                )
                return
            if path == "/api/hh/oauth/callback":
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                code = (params.get("code") or [""])[0].strip()
                state = (params.get("state") or [""])[0].strip()
                err = (params.get("error") or [""])[0].strip()
                if err:
                    self._send_json(400, {"error": f"OAuth hh.ru отклонён: {err}"})
                    return
                matched_state: str | None = None
                with runtime.lock:
                    for expected in list(runtime._oauth_states):
                        if runtime.oauth_client.verify_state(expected, state):
                            matched_state = expected
                            runtime._oauth_states.discard(expected)
                            break
                if matched_state is None or not code:
                    self._send_json(400, {"error": "Недействительный или устаревший OAuth state/code"})
                    return
                try:
                    tok = runtime.oauth_client.exchange_code(code)
                    runtime.hh_client.access_token = tok.access_token
                except RuntimeError as exc:
                    self._send_json(502, {"error": str(exc)})
                    return
                ok_html = (
                    "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
                    "<title>hh-agent OAuth</title></head><body>"
                    "<h1>Аккаунт hh.ru успешно подключён</h1>"
                    "<p>Токен сохранён локально. Вы можете закрыть эту вкладку и вернуться в панель hh-agent.</p>"
                    "</body></html>"
                )
                self._send_bytes(
                    200,
                    ok_html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    {"Content-Security-Policy": "default-src 'none'; base-uri 'none'"},
                )
                return
            if path == "/api/backup/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.backups.status() if runtime.backups else {"state": "disabled"})
                return
            if path == "/api/inbox/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.inbox.status() if runtime.inbox else {"state": "disabled"})
                return
            if path == "/api/autopilot/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.autopilot.status())
                return
            if path == "/api/agents/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, self._agent_settings(preview=True))
                return
            resume_route = _match_resume_export_route(path)
            if resume_route is not None:
                if not self._check_origin() or not self._check_auth():
                    return
                resume_ext, resume_vid = resume_route
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                channels = params["channels"][0].split(",") if "channels" in params else None
                vid = unquote(resume_vid).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    profile = runtime.profile
                if vac is None:
                    self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                    return
                pkg = ZeroFabricationResumeAdapter().adapt(vac, profile, contact_channels=channels)
                if resume_ext == "html":
                    self._send_bytes(
                        200,
                        pkg.single_column_html.encode("utf-8"),
                        "text/html; charset=utf-8",
                        {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'"},
                    )
                    return
                filename = f"resume_{safe_slug(vid, 'id')}.{resume_ext}"
                headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
                if resume_ext == "docx":
                    docx_bytes = export_adapted_resume_docx(pkg, profile, contact_channels=channels)
                    self._send_bytes(
                        200,
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers,
                    )
                elif resume_ext == "tex":
                    tex = export_adapted_resume_latex(pkg, profile, contact_channels=channels)
                    self._send_bytes(200, tex.encode("utf-8"), "application/x-tex; charset=utf-8", headers)
                else:
                    jr = export_adapted_resume_json_resume(pkg, profile, contact_channels=channels)
                    self._send_json(200, jr, headers)
                return
            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path == "/mcp" and runtime.enable_mcp:
                if not self._check_origin() or not self._check_auth():
                    return
                status, payload = handle_mcp_http_delete(self.headers.get("Mcp-Session-Id"), mcp_sessions)
                if payload is None:
                    self._send_bytes(status, b"", "application/json")
                else:
                    self._send_json(status, payload)
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path == "/mcp" and runtime.enable_mcp:
                if not self._check_origin() or not self._check_auth():
                    return
                status, payload, headers = handle_mcp_http_post(
                    runtime.mcp_registry,
                    raw_content_length=self.headers.get("Content-Length"),
                    rfile=self.rfile,
                    session_id=self.headers.get("Mcp-Session-Id"),
                    sessions=mcp_sessions,
                    max_body_bytes=_MAX_BODY_BYTES,
                )
                if payload is None:
                    self._send_bytes(status, b"", "application/json", headers)
                else:
                    self._send_json(status, payload, headers)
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
                if path == "/api/funnel/compare":
                    self._send_json(200, {"stages": compare_stages(body.get("samples", []))})
                    return
                if path == "/api/meetings":
                    action = body.get("action")
                    if action not in ("list", "save", "delete"):
                        raise ValueError("Выберите действие со встречей.")
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        if action != "list":
                            mid, rev = body.get("id", 0), body.get("revision", 0)
                            if (any(type(n) is not int or not 0 <= n < 2**63 for n in (mid, rev))
                                    or bool(mid) != bool(rev) or (action == "delete" and not mid)):
                                raise ValueError("Проверьте номер встречи и версию.")
                            values = meeting_values(body) if action == "save" else None
                            repo.save_meeting(str(body.get("vacancy_id", "")), values, mid, rev)
                        meetings = repo.list_meetings()
                    mark_overlaps(meetings)
                    for meeting in meetings:
                        meeting["calendar"] = calendar_entry(meeting, utc_now())
                        meeting.pop("uid")
                    self._send_json(200, {"meetings": meetings})
                    return
                if path == "/api/demo/seed":
                    vac_file = _resolve_fixture_path("sample_vacancies_osint.json")
                    vacs = load_vacancies(vac_file)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        results = runtime._build_pipeline(repo, demo=True).run_batch(vacs, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "count": len(results),
                            "results": [
                                {
                                    "vacancy_id": r.vacancy_id,
                                    "title": r.title,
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

                if path == "/api/career-gap":
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vacs = repo.list_vacancies(limit=100)
                    report = analyze_career_gap(runtime.profile, vacs)
                    self._send_json(200, dataclasses.asdict(report))
                    return

                if path == "/api/scorecard":
                    relocation = bool(body.get("relocation_ready", False))
                    ids_filter = {str(x) for x in (body.get("vacancy_ids") or []) if str(x).strip()}
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vacs = repo.list_vacancies(limit=100)
                    if ids_filter:
                        vacs = [v for v in vacs if v.vacancy_id in ids_filter]
                    self._send_json(200, compare_offers(vacs, runtime.profile, relocation_ready=relocation))
                    return

                if path == "/api/prompt-preview":
                    raw_text = str(body.get("text") or "")
                    self._send_json(200, preview_llm_payload(raw_text, runtime.profile))
                    return

                if path == "/api/ingest/batch":
                    raw_batch = str(body.get("raw_batch") or "").strip()
                    channel = str(body.get("channel") or "@batch_jobs")
                    if not raw_batch:
                        self._send_json(400, {"error": "raw_batch is required"})
                        return
                    chunks = [c.strip() for c in raw_batch.split("\n---\n") if c.strip()][:25]
                    parser = TelegramVacancyParser()
                    parsed_vacs = [parser.parse_raw_post(ch, channel=channel).vacancy for ch in chunks]
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        runtime._build_pipeline(repo).run_batch(parsed_vacs, runtime.profile)
                    self._send_json(200, compare_offers(parsed_vacs, runtime.profile))
                    return

                if path == "/api/ingest/jd":
                    jd_vac = _build_jd_vacancy(body)
                    rf = VacancyRedFlagDetector().analyze(jd_vac)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        res = runtime._build_pipeline(repo).process_vacancy(jd_vac, runtime.profile)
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
                    if not runtime.hh_client.access_token:
                        self._send_json(403, {"error": "Не настроен доступ к API hh.ru. Вставьте разрешённый текст вакансии вручную."})
                        return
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

                if path in {"/api/plan-day", "/api/search-lab"}:
                    regime_raw = str(body.get("regime") or SearchRegime.CORE_PRECISION.value).strip()
                    regime = SearchRegime(regime_raw)
                    active_interviews = max(0, int(body.get("active_interviews_week", 0)))
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vacs = repo.list_vacancies(limit=100)
                        profile = runtime.profile
                        records = {r.vacancy_id: r for r in repo.list_applications()}
                        pending = sum(
                            r.state in {ApplicationState.AWAITING_APPROVAL, ApplicationState.PAUSED_HUMAN_ACTION}
                            for r in records.values()
                        )
                        inspect_draft = batch_reviewer(profile)
                        blocked: dict[str, str] = {}
                        scores: dict[str, float] = {}
                        for vacancy in vacs:
                            vid = vacancy.vacancy_id
                            record = records.get(vid)
                            if not record:
                                blocked[vid] = "NOT_REVIEWED"
                            elif record.state not in {ApplicationState.AWAITING_APPROVAL, ApplicationState.APPROVED}:
                                blocked[vid] = record.pause_reason or record.state.value
                            elif record.judge_score is None or inspect_draft(record)["status"] != "ready":
                                blocked[vid] = "REVIEW_REQUIRED"
                            else:
                                scores[vid] = record.judge_score
                    if path == "/api/search-lab":
                        ready = [v for v in vacs if v.vacancy_id in scores]
                        comparison = compare_search(ready, profile, runtime.policy)
                        comparison["titles"] = {v.vacancy_id: v.title for v in ready}
                        self._send_json(200, comparison)
                        return
                    plan = PrecisionPortfolioPlanner().build_daily_plan(
                        vacs, profile, excluded=blocked, judge_scores=scores,
                        regime=regime,
                        active_interviews_week=active_interviews,
                        active_pending_reviews=int(body.get("active_pending_reviews", pending)),
                    )
                    self._send_json(200, dataclasses.asdict(plan))
                    return

                if path == "/api/recourse":
                    vid = str(body.get("vacancy_id") or "").strip()
                    target_score = float(body.get("target_score", 0.75))
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vac = repo.get_vacancy(vid)
                    if vac is None:
                        self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                        return
                    rec_out = ActionableRecourseEngine().find_recourse(
                        vac, runtime.profile, target_score=target_score
                    )
                    self._send_json(200, dataclasses.asdict(rec_out))
                    return

                if path in {"/api/prep/pack", "/api/prep/evaluate"}:
                    vid = str(body.get("vacancy_id") or "").strip()
                    role = str(body.get("interview_role", "technical"))
                    qid = str(body.get("question_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        profile = runtime.profile
                        if vid:
                            trace: list[dict[str, object]] = []
                            pack = saved_interview(repo, profile, vid, role, trace=trace)
                            if path == "/api/prep/pack":
                                self._send_json(200, {**dataclasses.asdict(pack), "trace": trace})
                                return
                            if "revision" in body and pack.revision != body["revision"]:
                                raise DraftChangedError("Профиль или вопросы изменились. Обновите план подготовки.")
                            question_obj = next((q for q in pack.mock_questions if q.question_id == qid), None)
                            if question_obj is None:
                                raise ValueError("Выберите вопрос из текущего плана подготовки.")
                        else:
                            if path == "/api/prep/pack" or not body.get("question"):
                                raise ValueError("Сначала выберите вакансию.")
                            question_obj = MockInterviewQuestion(
                                qid or "q_custom", "technical", str(body.get("topic") or ""),
                                str(body["question"]), (), (),
                            )
                    answer_text = body.get("answer_text")
                    if not isinstance(answer_text, str) or not answer_text.strip():
                        raise ValueError("Введите ответ для тренировки.")
                    eval_res = InterviewPrepEngine().evaluate_mock_answer(
                        question_obj, answer_text, profile, slot=profile.get_slot(pack.resume_id) if vid else None,
                    )
                    self._send_json(200, eval_res)
                    return

                if path == "/api/clarifications":
                    action = str(body.get("action") or "add").strip().lower()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        if action == "revoke":
                            cid = str(body.get("clarification_id") or "").strip()
                            ok = repo.revoke_clarification(cid)
                            self._send_json(200, {"revoked": ok, "clarification_id": cid})
                            return
                        q_pat = str(body.get("question_pattern") or "").strip()
                        ans = str(body.get("answer_text") or "").strip()
                        if not q_pat or not ans:
                            self._send_json(400, {"error": "question_pattern and answer_text are required"})
                            return
                        cid = repo.add_clarification(q_pat, ans, source="web_ui")
                    self._send_json(200, {"clarification_id": cid})
                    return

                if path in {"/api/profile/preview", "/api/profile/import"}:
                    result = runtime.import_profile(body, preview=path.endswith("/preview"))
                    self._send_json(200, result, {"Cache-Control": "no-store"})
                    return

                if path in {"/api/profile/merge-preview", "/api/profile/merge"}:
                    merge_out = runtime.merge_profile(body, preview=path.endswith("-preview"))
                    self._send_json(200, merge_out, {"Cache-Control": "no-store"})
                    return

                if path == "/api/profile/coach-facts":
                    vid_opt = str(body.get("vacancy_id") or "").strip()
                    target_vac = None
                    if vid_opt:
                        with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                            target_vac = repo.get_vacancy(vid_opt)
                        if target_vac is None:
                            self._send_json(404, {"error": f"Vacancy not found: {vid_opt}"})
                            return
                    with runtime.lock:
                        prof_cur = runtime.profile
                    self._send_json(200, audit_fact_ledger_star_car(prof_cur, target_vac), {"Cache-Control": "no-store"})
                    return

                if path == "/api/profile/rollback":
                    sid = str(body.get("snapshot_id") or "").strip()
                    if not sid:
                        self._send_json(400, {"error": "snapshot_id is required"})
                        return
                    self._send_json(200, runtime.rollback_profile(sid), {"Cache-Control": "no-store"})
                    return

                if path.startswith("/api/applications/") and path.endswith("/approve"):
                    vid = unquote(path[len("/api/applications/") : -len("/approve")]).strip()
                    if body.get("approve_only", True) is not True:
                        self._send_json(400, {"error": "После ручной отправки используйте confirm-sent."})
                        return
                    revision = body.get("revision")
                    if not isinstance(revision, str) or not revision:
                        self._send_json(428, {"error": "Обновите очередь и передайте версию проверенного письма."})
                        return
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        updated = runtime._build_pipeline(repo).approve_draft(
                            vid, profile=runtime.profile, expected_revision=revision,
                        )
                    self._send_json(200, {
                        "vacancy_id": updated.vacancy_id, "state": updated.state.value,
                        "approval_revision": approval_revision(updated),
                    })
                    return

                if path.startswith("/api/applications/") and path.endswith("/recheck"):
                    vid = unquote(path[len("/api/applications/") : -len("/recheck")]).strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        item = runtime._build_pipeline(repo).recheck(
                            vid, runtime.profile, requirement=str(body.get("requirement") or ""),
                        )
                    self._send_json(200, {"state": item.state.value, "reason": item.reason})
                    return

                if path.startswith("/api/applications/") and path.endswith(("/confirm-sent", "/revoke")):
                    encoded, action = path[len("/api/applications/"):].rsplit("/", 1)
                    vid = unquote(encoded).strip()
                    receipt = body.get("approval_revision")
                    if not isinstance(receipt, str) or not receipt:
                        self._send_json(428, {"error": "Нужна актуальная версия одобрения. Обновите очередь."})
                        return
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        pipeline = runtime._build_pipeline(repo)
                        if action == "revoke":
                            result_record = pipeline.revoke_approval(vid, expected_revision=receipt)
                        else:
                            result_record = pipeline.confirm_submitted(vid, expected_revision=receipt)
                    self._send_json(200, {"vacancy_id": result_record.vacancy_id, "state": result_record.state.value})
                    return

                if path.startswith("/api/applications/") and path.endswith("/redraft"):
                    vid = unquote(path[len("/api/applications/") : -len("/redraft")]).strip()
                    req_style = str(body.get("letter_style") or "").strip() or None
                    reselect_slot = body.get("reselect_slot", False)
                    if not isinstance(reselect_slot, bool):
                        raise ValueError("reselect_slot должен быть логическим значением.")
                    selected = None
                    if "fact_ids" in body:
                        ids = body["fact_ids"]
                        if not isinstance(ids, list) or not all(isinstance(fid, str) for fid in ids):
                            raise ValueError("fact_ids должен быть списком идентификаторов.")
                        selected = frozenset(ids)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vac = repo.get_vacancy(vid)
                        if vac is None:
                            self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                            return
                        updated = runtime._build_pipeline(repo).redraft_awaiting(
                            vac,
                            runtime.profile,
                            letter_style=req_style,
                            reselect_slot=reselect_slot,
                            selected_fact_ids=selected,
                            expected_revision=body.get("revision"),
                        )
                    self._send_json(
                        200,
                        {
                            "vacancy_id": updated.vacancy_id,
                            "state": updated.state.value,
                            "resume_id": updated.resume_id,
                            "letter_style": updated.letter_style,
                            "judge_score": updated.judge_score,
                            "cover_letter": updated.cover_letter,
                        },
                    )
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
                        if target_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
                            self._send_json(400, {"error": f"Illegal transition: {from_state.value} -> {target_state.value}"})
                            return
                        event = ApplicationStateMachine.transition(
                            rec,
                            target_state,
                            f"WEB_OUTCOME:{target_state.value}",
                            now=utc_now(),
                        )
                        pull_already = rec.bandit_pull_counted
                        if rec.resume_id and target_state in {
                            ApplicationState.VIEWED,
                            ApplicationState.CHAT_AI_FOLLOWUP,
                            ApplicationState.INVITED,
                            ApplicationState.REJECTED,
                        }:
                            arm_id = ThompsonSamplingRouter.make_arm_id(
                                rec.resume_id, rec.letter_style or "direct_tech_bullets"
                            )
                            arms = {a.arm_id: a for a in repo.bandit_get_arms()}
                            if arm_id in arms:
                                router = ThompsonSamplingRouter()
                                updated_arm = router.update_arm_incremental(
                                    arms[arm_id],
                                    prev_outcome=from_state,
                                    outcome=target_state,
                                    pull_already_counted=pull_already,
                                )
                                repo.bandit_upsert_arm(updated_arm)
                                if updated_arm.pulls > arms[arm_id].pulls:
                                    rec.bandit_pull_counted = True
                        repo.commit_transition_atomic(rec, event)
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
                    gap_diff = compute_keyword_gap_diff(vac, runtime.profile)
                    llm = build_llm_provider(runtime.policy, runtime.settings, provider_mode=runtime.llm_mode)
                    prep = InterviewPrepEngine(llm).build_prep_pack(vac, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": vid,
                            "hh_twin": dataclasses.asdict(twin),
                            "ats_score": dataclasses.asdict(ats.ats_score),
                            "keyword_gap_diff": gap_diff,
                            "truth_grounded": ats.truth_grounded,
                            "evidence": ats.tailored_bullets,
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

                if path == "/api/profile/upload-file":
                    upload_res = runtime.upload_resume_file(
                        filename=str(body.get("filename") or "resume.txt"),
                        content_b64=str(body.get("content_b64") or ""),
                        candidate_id=str(body.get("candidate_id") or "cand_local_001"),
                        persist=bool(body.get("persist", True)),
                    )
                    self._send_json(200, upload_res)
                    return

                if path == "/api/ingest/career-feed":
                    feed_res = runtime.ingest_career_feed_upload(
                        filename=str(body.get("filename") or ""),
                        content_b64=str(body.get("content_b64") or ""),
                        max_age_days=body.get("max_age_days", 30),
                    )
                    self._send_json(200, feed_res, {"Cache-Control": "no-store"})
                    return

                if path == "/api/express":
                    vid = str(body.get("vacancy_id") or "").strip()
                    if vid:
                        with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                            vac = repo.get_vacancy(vid)
                        if vac is None:
                            self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                            return
                    else:
                        vac = _build_jd_vacancy(body)
                    with runtime.lock:
                        prof_snap = runtime.profile
                        pol_snap = runtime.policy
                    exp_res = analyze_vacancy_express(
                        vac,
                        prof_snap,
                        policy=pol_snap,
                        compact=bool(body.get("compact", False)),
                    )
                    self._send_json(200, exp_res)
                    return

                if path == "/api/autopilot/start":
                    raw_q = body.get("queries")
                    queries = [str(x).strip() for x in raw_q if str(x).strip()] if isinstance(raw_q, list) else None
                    immediate = body.get("run_immediately", True)
                    if not isinstance(immediate, bool):
                        raise ValueError("run_immediately принимает только true или false")
                    st = runtime.autopilot.start(
                        queries=queries,
                        area=str(body.get("area")) if body.get("area") is not None else None,
                        per_page=int(body["per_page"]) if body.get("per_page") is not None else None,
                        hydrate=int(body["hydrate"]) if body.get("hydrate") is not None else None,
                        interval_minutes=int(body.get("interval_minutes", 60)),
                        run_immediately=immediate,
                    )
                    self._send_json(200, st)
                    return

                if path == "/api/autopilot/run-once":
                    raw_q = body.get("queries")
                    queries = [str(x).strip() for x in raw_q if str(x).strip()] if isinstance(raw_q, list) else None
                    st = runtime.autopilot.run_once(
                        queries=queries,
                        area=str(body.get("area")) if body.get("area") is not None else None,
                        per_page=int(body["per_page"]) if body.get("per_page") is not None else None,
                        hydrate=int(body["hydrate"]) if body.get("hydrate") is not None else None,
                    )
                    self._send_json(200, st)
                    return

                if path == "/api/autopilot/stop":
                    self._send_json(200, runtime.autopilot.stop())
                    return

                if path == "/api/story-bank/adapt":
                    question = str(body.get("question") or "").strip()
                    if not question:
                        raise ValueError("question is required")
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        sb_records = repo.list_applications()
                        prof_snap = runtime.profile
                    bank = StoryBank()
                    bank.extract_from_applications(sb_records, prof_snap, require_verified=False)
                    raw_ids = body.get("fact_ids")
                    if isinstance(raw_ids, list) and raw_ids:
                        story = bank.add_story(
                            prof_snap,
                            [str(x) for x in raw_ids if str(x).strip()],
                            require_verified=bool(body.get("require_verified", False)),
                        )
                    else:
                        if not bank.stories and prof_snap.evidence_facts:
                            bank.add_story(prof_snap, (prof_snap.evidence_facts[0].fact_id,), require_verified=False)
                        picked = bank.select_stories_for_question(question, n=1)
                        if not picked:
                            raise ValueError("NO_ELIGIBLE_STORIES")
                        story = picked[0]
                    self._send_json(200, bank.adapt_story(story, question, prof_snap))
                    return

                if path == "/api/followup/schedule":
                    vid = str(body.get("vacancy_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        rec = repo.get_application(vid)
                    if rec is None:
                        raise KeyError(vid)
                    stage_override = str(body["stage_override"]) if body.get("stage_override") else None
                    actions = FollowupCadence().compute_followup_schedule(rec, stage_override=stage_override)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": rec.vacancy_id,
                            "state": rec.state.value,
                            "actions": [a.to_dict() for a in actions],
                            "draft_only": True,
                            "auto_send": False,
                        },
                    )
                    return

                if path == "/api/followup/draft":
                    vid = str(body.get("vacancy_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        rec = repo.get_application(vid)
                        prof_snap = runtime.profile
                    if rec is None:
                        raise KeyError(vid)
                    stage_override = str(body["stage_override"]) if body.get("stage_override") else None
                    cadence = FollowupCadence()
                    actions = cadence.compute_followup_schedule(rec, stage_override=stage_override)
                    if not actions:
                        raise ValueError("NO_FOLLOWUP_ACTION_AVAILABLE")
                    bank = StoryBank()
                    bank.extract_from_applications((rec,), prof_snap, require_verified=False)
                    self._send_json(200, cadence.generate_followup_draft(rec, actions[0], prof_snap, story_bank=bank))
                    return

                if path == "/api/reply/classify":
                    vid = str(body.get("vacancy_id") or "").strip()
                    text = str(body.get("text") or "")
                    days_silent = int(body["days_silent"]) if body.get("days_silent") is not None else None
                    clf = ReplyClassifier()
                    classification = clf.classify_reply(text, days_since_last_contact=days_silent)
                    rec = None
                    if vid:
                        with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                            rec = repo.get_application(vid)
                    if rec is None:
                        rec = ApplicationRecord(
                            vacancy_id=vid or "vac_reply",
                            employer_id="emp_ui",
                            state=ApplicationState.SUBMITTED,
                        )
                    suggestion = clf.suggest_tracker_update(rec, classification)
                    self._send_json(
                        200,
                        {
                            "classification": classification.to_dict(),
                            "suggestion": suggestion.to_dict(),
                            "auto_applied": False,
                        },
                    )
                    return

                if path == "/api/offer/read":
                    text = str(body.get("contract_text") or "").strip()
                    if not text:
                        raise ValueError("contract_text is required")
                    companion = ContractCompanion()
                    clauses = companion.read_contract(text)
                    contract_pack = companion.generate_lawyer_questions(clauses)
                    self._send_json(200, {"clauses": [c.to_dict() for c in clauses], **contract_pack})
                    return

                if path == "/api/offer/salary-gap":
                    gap = SalaryGapAnalyzer().analyze(
                        desired=body["desired_net_rub"],
                        advertised=body.get("advertised_amount"),
                        offered=body["offered_amount"],
                        currency=str(body.get("currency") or "RUR"),
                        gross=bool(body.get("gross", False)),
                        same_market=bool(body.get("same_market", True)),
                        competing_offer=body.get("competing_amount"),
                    )
                    clauses = []
                    if body.get("contract_text"):
                        clauses = ContractCompanion().read_contract(str(body["contract_text"]))
                    self._send_json(
                        200,
                        {"gap": gap.to_dict(), "negotiation_draft": generate_negotiation_draft(gap, clauses)},
                    )
                    return

                if path == "/api/agents/connect":
                    preview = body.get("dry_run", False)
                    if type(preview) is not bool:
                        raise ValueError("dry_run должен быть логическим значением")
                    if not preview and body.keys() - {"dry_run", "verify_live"}:
                        raise ValueError("Адрес и файлы конфигурации можно задать только через CLI")
                    self._send_json(200, self._agent_settings(preview=preview))
                    return

                self._send_json(404, {"error": "Not found"})
            except KeyError:
                self._send_json(404, {"error": "Resource not found"})
            except HumanInterventionRequired:
                self._send_json(403, {"error": "Площадка запросила действие человека. Откройте hh.ru и проверьте доступ. "
                                               "Для разбора текста доступен ручной ввод."})
            except (MandateError, SecurityViolationError) as exc:
                self._send_json(403, {"error": str(exc)})
            except (AlreadyRunningError, DraftChangedError, IllegalStateTransitionError) as exc:
                self._send_json(409, {"error": str(exc)})
            except (ValueError, HHAgentError) as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception:
                traceback.print_exc(file=sys.stderr)
                self._send_json(500, {"error": "Internal server error"})

    return _WebHandler


def create_web_dashboard_server(
    *,
    policy: ApplicationPolicy,
    profile: CandidateProfile,
    db_path: str | Path,
    review_dir: str | Path = "outputs/review_queue",
    policy_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8787,
    enable_mcp: bool = False,
    tool_profile: str = "full",
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
    llm_mode: str = "auto",
    hh_client: OfficialHHApiClient | None = None,
) -> tuple[ThreadingHTTPServer, _DashboardRuntime]:
    """Создаёт `ThreadingHTTPServer` локального Web Control Center (fail-closed для не-loopback)."""
    if not is_loopback_host(host) and not auth_token:
        raise ValueError("Non-loopback Web Control Center binding requires Bearer auth token (--auth-token-env)")
    effective_hosts = list(allowed_hosts)
    clean_host = host.strip().lower().strip("[]")
    if clean_host not in {"0.0.0.0", "::", ""} and not is_loopback_host(clean_host):
        effective_hosts.append(clean_host)
    runtime = _DashboardRuntime(
        policy=policy,
        profile=profile,
        db_path=db_path,
        review_dir=review_dir,
        policy_path=policy_path,
        profile_path=profile_path,
        enable_mcp=enable_mcp,
        tool_profile=tool_profile,
        llm_mode=llm_mode,
        hh_client=hh_client,
    )
    handler = _make_handler(
        runtime,
        auth_token=auth_token,
        allowed_origins=tuple(allowed_origins),
        allowed_hosts=tuple(effective_hosts),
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
    profile_path: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8787,
    enable_mcp: bool = False,
    tool_profile: str = "full",
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
    llm_mode: str = "auto",
    open_browser: bool = False,
    inbox_dir: Path | None = None,
    daily_backup_dir: Path | None = None,
) -> None:
    server, runtime = create_web_dashboard_server(
        policy=policy,
        profile=profile,
        db_path=db_path,
        review_dir=review_dir,
        policy_path=policy_path,
        profile_path=profile_path,
        host=host,
        port=port,
        enable_mcp=enable_mcp,
        tool_profile=tool_profile,
        auth_token=auth_token,
        allowed_origins=allowed_origins,
        allowed_hosts=allowed_hosts,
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
        if inbox_dir is not None:
            runtime.start_inbox(inbox_dir)
        if daily_backup_dir is not None:
            runtime.start_daily_backups(daily_backup_dir)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if runtime.inbox is not None:
            runtime.inbox.stop()
        if runtime.backups is not None:
            runtime.backups.stop()
        runtime.autopilot.stop()
        server.server_close()


def main_cli(argv: list[str] | None = None) -> int:
    """Та же конфигурация и защита профиля, что у команды serve."""
    from .cli import main

    return main(["serve", *(sys.argv[1:] if argv is None else argv)])
