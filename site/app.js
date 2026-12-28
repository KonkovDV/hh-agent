(() => {
  "use strict";

  const I18N = {
    ru: {
      skip: "Перейти к содержимому",
      navArch: "Архитектура",
      navSim: "Симулятор",
      navCases: "Кейсы",
      navStrategy: "Стратегия",
      navDemos: "Демо",
      navPillars: "Ядро",
      navStart: "Запуск",
      navScope: "Границы",
      eyebrow: "Python 3.12+ stdlib · MIT",
      heroTitle: "Поиск работы на hh.ru с проверкой фактов",
      heroLead: "Сопоставьте вакансию со своим опытом. Проверьте, на какие факты опирается резюме, отредактируйте письмо и отправьте отклик сами.",
      ctaRepo: "Репозиторий GitHub",
      ctaSim: "Попробовать симулятор",
      ctaAts: "Пример резюме",
      ctaKanban: "Канбан-доска",
      ctaDocs: "Документация",
      kpiTests: "тестовых функций в исходниках",
      kpiMcp: "MCP-инструментов (JSON-RPC 2.0)",
      kpiDocs: "документов в docs/",
      kpiSavings: "доля учебных вакансий без вызова модели",
      archTitle: "Как устроена оценка резюме",
      archLead: "Симулятор отдельно оценивает видимость в поиске и соответствие вакансии при отклике. Условия и веса заданы в проекте. Внутренние настройки hh.ru неизвестны.",
      simTitle: "Что меняет оценку",
      simLead: "Измените город, видимость или дату обновления резюме. Значения на шкалах показывают результат модели. По ним нельзя предсказать приглашение.",
      simHard: "Жёсткие условия (Conditions)",
      lblVisible: "visible_to_all",
      lblFresh: "Возраст <= 42 дн.",
      lblArea: "Совпадает город",
      lblFormat: "Совпадает формат",
      lblVerified: "Бейдж тестов/Госуслуг",
      lblCutoff: "Cutoff-вето судьи",
      lblWaves: "Волны Deep Search",
      lblDilution: "Размытие навыков (dilution)",
      lblAtom: "Ошибки атомарности цитат",
      lblTenure: "Релевантный стаж (лет)",
      gPush: "Push survival",
      gPull: "Pull survival",
      gCombined: "Combined (OR)",
      casesTitle: "Два учебных примера",
      casesLead: "Показатели рассчитаны на вымышленных вакансиях при сборке сайта.",
      stratTitle: "Сравнение стратегий поиска",
      stratLead: "Для расчёта взяты 60 дней и 18 подходящих вакансий в день. Все результаты получены в симуляторе.",
      demosTitle: "Примеры документов и отчётов",
      demosLead: "Все файлы ниже собраны из учебного профиля и вымышленных вакансий.",
      pillarsTitle: "Что проверяет программа",
      pillarsLead: "У каждой проверки своя задача и свои ограничения.",
      qsTitle: "Быстрый старт",
      qsLead: "Запустите одну команду из корня проекта с Python 3.12 или новее. Учебная панель откроется по адресу http://127.0.0.1:8787/.",
      scopeTitle: "Возможности и ограничения",
      scopeLead: "Исходный код и тесты перечислены в реестре проверок.",
      copy: "Копировать",
      copied: "Скопировано",
      weakPrefix: "Слабое звено: ",
      levPrefix: "Рычаг #1: ",
    },
    en: {
      skip: "Skip to content",
      navArch: "Architecture",
      navSim: "Simulator",
      navCases: "Cases",
      navStrategy: "Strategy",
      navDemos: "Demos",
      navPillars: "Kernel",
      navStart: "Quickstart",
      navScope: "Scope",
      eyebrow: "Python 3.12+ stdlib · MIT",
      heroTitle: "Review the evidence behind your job applications",
      heroLead: "Compare a job description with your experience. Review the source of each résumé bullet, edit your cover letter and apply yourself.",
      ctaRepo: "GitHub Repository",
      ctaSim: "Try the simulator",
      ctaAts: "Sample résumé",
      ctaKanban: "Kanban Board",
      ctaDocs: "Documentation",
      kpiTests: "test functions in the source tree",
      kpiMcp: "MCP tools (JSON-RPC 2.0)",
      kpiDocs: "documents in docs/",
      kpiSavings: "sample vacancies evaluated without a model call",
      archTitle: "How résumé scoring works",
      archLead: "The simulator models search visibility and application fit separately. It uses local assumptions. The internal settings of hh.ru are unknown.",
      simTitle: "Explore the scoring model",
      simLead: "Change location, visibility or freshness to see the effect on the model. The scores cannot predict interview invitations.",
      simHard: "Hard Conditions",
      lblVisible: "visible_to_all",
      lblFresh: "Age <= 42 days",
      lblArea: "City matches",
      lblFormat: "Work format matches",
      lblVerified: "Verified skill badge",
      lblCutoff: "Judge cutoff veto",
      lblWaves: "Deep Search waves",
      lblDilution: "Skill dilution",
      lblAtom: "Citation atomicity warnings",
      lblTenure: "Relevant tenure (yrs)",
      gPush: "Push survival",
      gPull: "Pull survival",
      gCombined: "Combined (OR)",
      casesTitle: "Two worked examples",
      casesLead: "These scores use fictional vacancies and are calculated during the site build.",
      stratTitle: "Comparing search strategies",
      stratLead: "The simulation assumes 18 relevant vacancies per day over 60 days. All outcomes are synthetic.",
      demosTitle: "Sample résumés and reports",
      demosLead: "All examples use a sample profile and fictional vacancies.",
      pillarsTitle: "What the application checks",
      pillarsLead: "Each check has a specific purpose and limits.",
      qsTitle: "Quickstart",
      qsLead: "Run a command from the checkout with Python 3.12 or newer, then visit http://127.0.0.1:8787/.",
      scopeTitle: "Capabilities and limitations",
      scopeLead: "The verification registry links to the code and tests.",
      copy: "Copy",
      copied: "Copied",
      weakPrefix: "Weakest link: ",
      levPrefix: "Top leverage: ",
    },
  };

  let lang = "ru";
  const READER_NAMES = [
    "#1 Base Boolean Search",
    "#2 Smart Search (42d)",
    "#3 Response ML Sorting",
    "#4 LLM Neuro-Screening",
    "#5 Deep Search Agent",
    "#6 ML Tenure in Role",
    "#7 Human 6-8s Card",
    "#8 Antifraud & Profile",
  ];

  const themeBtn = document.getElementById("theme-toggle");
  const langBtn = document.getElementById("lang-toggle");

  function setTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    if (themeBtn) themeBtn.textContent = theme === "dark" ? "☾" : "☀";
    try {
      localStorage.setItem("hh-agent-theme", theme);
    } catch (_) {
      /* ignore storage errors */
    }
  }

  let initialTheme = "light";
  try {
    const saved = localStorage.getItem("hh-agent-theme");
    if (saved === "dark" || saved === "light") {
      initialTheme = saved;
    } else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
      initialTheme = "dark";
    }
  } catch (_) {
    /* ignore */
  }
  setTheme(initialTheme);

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
      setTheme(cur === "dark" ? "light" : "dark");
    });
  }

  function applyLang(next) {
    lang = next;
    document.documentElement.lang = next;
    if (langBtn) langBtn.textContent = next === "ru" ? "EN" : "RU";
    const dict = I18N[next];
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      if (key && dict[key]) el.textContent = dict[key];
    });
    updateSimulator();
  }

  if (langBtn) {
    langBtn.addEventListener("click", () => applyLang(lang === "ru" ? "en" : "ru"));
  }

  const els = {
    visible: document.getElementById("sim-visible"),
    fresh: document.getElementById("sim-fresh"),
    area: document.getElementById("sim-area"),
    format: document.getElementById("sim-format"),
    verified: document.getElementById("sim-verified"),
    cutoff: document.getElementById("sim-cutoff"),
    waves: document.getElementById("sim-waves"),
    dilution: document.getElementById("sim-dilution"),
    atom: document.getElementById("sim-atom"),
    tenure: document.getElementById("sim-tenure"),
    valWaves: document.getElementById("val-waves"),
    valDilution: document.getElementById("val-dilution"),
    valAtom: document.getElementById("val-atom"),
    valTenure: document.getElementById("val-tenure"),
    outPush: document.getElementById("out-push"),
    outPull: document.getElementById("out-pull"),
    outCombined: document.getElementById("out-combined"),
    outWeakest: document.getElementById("out-weakest"),
    outLeverage: document.getElementById("out-leverage"),
    bars: document.getElementById("reader-bars"),
  };

  function clamp01(v) {
    return Math.max(0, Math.min(1, v));
  }

  function computeState() {
    const visible = Boolean(els.visible.checked);
    const fresh = Boolean(els.fresh.checked);
    const area = Boolean(els.area.checked);
    const format = Boolean(els.format.checked);
    const verified = Boolean(els.verified.checked);
    const cutoff = Boolean(els.cutoff.checked);
    const waves = Number(els.waves.value);
    const dilution = Number(els.dilution.value) / 100;
    const atom = Number(els.atom.value);
    const tenure = Number(els.tenure.value);

    const blockers = [];
    if (!visible) blockers.push({ id: 2, code: "NOT_VISIBLE_TO_ALL" });
    if (!fresh) blockers.push({ id: 2, code: "FRESHNESS_GT_42D" });
    if (!area) blockers.push({ id: 1, code: "AREA_MISMATCH" });
    if (!format) blockers.push({ id: 1, code: "WORK_FORMAT_MISMATCH" });

    const hardPassed = blockers.length === 0;
    const r1Blocked = !area || !format;
    const r2Blocked = !visible || !fresh;

    const r1 = r1Blocked ? 0 : clamp01(0.45 + 0.11 * waves);
    const r2 = r2Blocked ? 0 : clamp01(0.95 - 0.25 * dilution);
    const r3 = clamp01(0.98 - 0.45 * dilution);
    const r4 = cutoff ? 0.05 : clamp01(1.0 - Math.min(0.28, 0.06 * atom));
    const cov = waves / 5;
    const r5 = hardPassed ? clamp01(cov * (0.41 + 0.59 * (0.55 + 0.45 * (1 - dilution)))) : 0;
    const r6 = tenure <= 0 ? 0.1 : clamp01(tenure / 3.0);
    const r7 = clamp01((fresh ? 0.75 : 0.55) + (verified ? 0.15 : 0) + (dilution < 0.4 ? 0.1 : 0));
    const r8 = clamp01(verified ? 1.0 : 0.88);

    const scores = [0, r1, r2, r3, r4, r5, r6, r7, r8];
    const blocked = [false, r1Blocked, r2Blocked, false, cutoff, !hardPassed, false, false, false];
    const push = r3 * r4 * r6 * r7 * r8;
    const pull = hardPassed ? r1 * r2 * r5 * r4 * r6 * r7 * r8 : 0;
    const combined = 1 - (1 - push) * (1 - pull);

    const blockerOwners = new Set(blockers.map((b) => b.id));
    let bestDelta = -1;
    let bestId = 0;
    for (let i = 1; i <= 8; i += 1) {
      if (scores[i] >= 0.9) continue;
      const sim = scores.slice();
      sim[i] = 0.95;
      const simPush = sim[3] * sim[4] * sim[6] * sim[7] * sim[8];
      const unlocked = hardPassed || (blockerOwners.size === 1 && blockerOwners.has(i));
      if (!hardPassed && unlocked) {
        if (sim[5] === 0) sim[5] = Math.max(0.35, cov);
        if (i === 2 && sim[1] === 0) sim[1] = 0.65;
      }
      const simPull = unlocked ? sim[1] * sim[2] * sim[5] * sim[4] * sim[6] * sim[7] * sim[8] : 0;
      const simComb = 1 - (1 - simPush) * (1 - simPull);
      const delta = Math.max(0, simComb - combined);
      if (delta > bestDelta) {
        bestDelta = delta;
        bestId = i;
      }
    }

    let weakestId = 1;
    for (let i = 2; i <= 8; i += 1) {
      if (scores[i] < scores[weakestId]) weakestId = i;
    }

    return { scores, blocked, push, pull, combined, hardPassed, weakestId, bestId, bestDelta };
  }

  function updateSimulator() {
    if (!els.bars) return;
    els.valWaves.textContent = `${els.waves.value}/5`;
    els.valDilution.textContent = `${els.dilution.value}%`;
    els.valAtom.textContent = els.atom.value;
    els.valTenure.textContent = Number(els.tenure.value).toFixed(1);

    const st = computeState();
    els.outPush.textContent = `${(st.push * 100).toFixed(1)}%`;
    els.outPull.textContent = st.hardPassed ? `${(st.pull * 100).toFixed(1)}%` : "0.0% (Zero-Link)";
    els.outCombined.textContent = `${(st.combined * 100).toFixed(1)}%`;

    els.bars.textContent = "";
    for (let i = 1; i <= 8; i += 1) {
      const val = st.scores[i];
      const row = document.createElement("div");
      row.className = "reader-bar";

      const label = document.createElement("span");
      label.textContent = READER_NAMES[i - 1];

      const track = document.createElement("div");
      track.className = "bar-track";
      const fill = document.createElement("div");
      const tone = st.blocked[i] || val <= 0 ? "bar-fill-blocked" : val >= 0.72 ? "bar-fill-strong" : "bar-fill-weak";
      fill.className = `bar-fill ${tone}`;
      fill.style.width = `${Math.round(val * 100)}%`;
      track.appendChild(fill);

      const num = document.createElement("span");
      num.className = "bar-num";
      num.textContent = `${Math.round(val * 100)}%`;

      row.appendChild(label);
      row.appendChild(track);
      row.appendChild(num);
      els.bars.appendChild(row);
    }

    const dict = I18N[lang];
    els.outWeakest.textContent = `${dict.weakPrefix}${READER_NAMES[st.weakestId - 1]} (${Math.round(st.scores[st.weakestId] * 100)}%)`;
    els.outLeverage.textContent =
      st.bestId > 0
        ? `${dict.levPrefix}${READER_NAMES[st.bestId - 1]} → +${(st.bestDelta * 100).toFixed(1)} pp`
        : `${dict.levPrefix}—`;
  }

  function applyPreset(cfg) {
    els.visible.checked = cfg.visible;
    els.fresh.checked = cfg.fresh;
    els.area.checked = cfg.area;
    els.format.checked = cfg.format;
    els.verified.checked = cfg.verified;
    els.cutoff.checked = cfg.cutoff;
    els.waves.value = String(cfg.waves);
    els.dilution.value = String(cfg.dilution);
    els.atom.value = String(cfg.atom);
    els.tenure.value = String(cfg.tenure);
    updateSimulator();
  }

  const bindClick = (id, fn) => {
    const node = document.getElementById(id);
    if (node) node.addEventListener("click", fn);
  };
  bindClick("preset-fintech", () => applyPreset({ visible: true, fresh: true, area: true, format: true, verified: true, cutoff: false, waves: 5, dilution: 45, atom: 3, tenure: 4.5 }));
  bindClick("preset-hidden", () => applyPreset({ visible: false, fresh: true, area: true, format: true, verified: true, cutoff: false, waves: 5, dilution: 30, atom: 0, tenure: 4.5 }));
  bindClick("preset-stale", () => applyPreset({ visible: true, fresh: false, area: true, format: true, verified: true, cutoff: false, waves: 3, dilution: 40, atom: 1, tenure: 3.5 }));
  bindClick("preset-cutoff", () => applyPreset({ visible: true, fresh: true, area: true, format: true, verified: true, cutoff: true, waves: 5, dilution: 20, atom: 2, tenure: 4.0 }));

  [els.visible, els.fresh, els.area, els.format, els.verified, els.cutoff, els.waves, els.dilution, els.atom, els.tenure]
    .filter(Boolean)
    .forEach((node) => node.addEventListener("input", updateSimulator));

  // Tabs & copy button
  const tabBtns = document.querySelectorAll(".tab-btn");
  const codeBlocks = {
    ps: document.getElementById("code-ps"),
    bash: document.getElementById("code-bash"),
    mcp: document.getElementById("code-mcp"),
    docker: document.getElementById("code-docker"),
  };
  let activeTab = "ps";
  tabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = btn.getAttribute("data-tab") || "ps";
      tabBtns.forEach((b) => b.classList.toggle("active", b === btn));
      Object.entries(codeBlocks).forEach(([k, pre]) => {
        if (pre) pre.classList.toggle("hidden", k !== activeTab);
      });
    });
  });

  const copyBtn = document.getElementById("copy-btn");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const pre = codeBlocks[activeTab];
      if (!pre || !navigator.clipboard) return;
      try {
        await navigator.clipboard.writeText(pre.textContent || "");
        const prev = I18N[lang].copy;
        copyBtn.textContent = I18N[lang].copied;
        setTimeout(() => { copyBtn.textContent = prev; }, 1400);
      } catch (_) {
        /* ignore clipboard rejection */
      }
    });
  }

  updateSimulator();
})();
