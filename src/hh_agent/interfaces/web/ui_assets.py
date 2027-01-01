"""Статические ресурсы и HTML-шаблон локальной панели управления."""

from __future__ import annotations

import html
from typing import Final

from hh_agent import __version__

from ..interview_ui import PREP_CSS, PREP_HTML, PREP_JS
from ..meetings_ui import MEETINGS_CSS, MEETINGS_HTML, MEETINGS_JS

_CSP_HEADER: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'"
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
