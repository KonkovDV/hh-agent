(() => {
  "use strict";

  const root = document.documentElement;
  const en = root.lang === "en";
  const byId = (id) => document.getElementById(id);
  const theme = byId("theme");
  const system = matchMedia("(prefers-color-scheme: dark)");
  let preferred;
  try { preferred = localStorage.getItem("hh-theme"); } catch { /* Storage may be blocked. */ }
  function applyTheme() {
    const dark = preferred ? preferred === "dark" : system.matches;
    root.dataset.theme = dark ? "dark" : "light";
    theme.setAttribute("aria-pressed", String(dark));
  }
  applyTheme();
  theme.hidden = false;
  theme.addEventListener("click", () => {
    preferred = root.dataset.theme === "dark" ? "light" : "dark";
    applyTheme();
    try { localStorage.setItem("hh-theme", preferred); } catch { /* Session only. */ }
  });
  system.addEventListener?.("change", applyTheme);

  const language = byId("lang-toggle");
  function keepSection() {
    language.hash = byId(location.hash.slice(1)) ? location.hash : "";
  }
  keepSection();
  window.addEventListener("hashchange", keepSection);

  // Before the script loads all examples and commands are readable.
  for (const group of document.querySelectorAll("[data-switch]")) {
    const list = group.querySelector(".tabs");
    const tabs = Array.from(list.querySelectorAll("button"));
    const panels = tabs.map(tab => byId(tab.getAttribute("aria-controls")));
    const activate = (index) => {
      tabs.forEach((tab, i) => {
        tab.setAttribute("aria-selected", String(index === i));
        tab.tabIndex = index === i ? 0 : -1;
        panels[i].hidden = i !== index;
      });
    };
    list.setAttribute("role", "tablist");
    tabs.forEach((tab, i) => {
      const panel = panels[i];
      tab.id = "tab-" + panel.id;
      tab.setAttribute("role", "tab");
      panel.querySelector(".fallback").hidden = true;
      panel.setAttribute("role", "tabpanel");
      panel.setAttribute("aria-labelledby", tab.id);
      panel.tabIndex = 0;
      tab.addEventListener("click", () => activate(i));
      tab.addEventListener("keydown", event => {
        const n = tabs.length;
        const keys = {ArrowLeft: (i + n - 1) % n, ArrowRight: (i + 1) % n, Home: 0, End: n - 1};
        if (!Object.hasOwn(keys, event.key)) return;
        event.preventDefault();
        activate(keys[event.key]);
        tabs[keys[event.key]].focus();
      });
    });
    const showLinked = () => {
      const index = panels.findIndex(panel => panel.id === location.hash.slice(1));
      if (index >= 0) activate(index);
    };
    activate(0);
    showLinked();
    window.addEventListener("hashchange", showLinked);
    list.hidden = false;
  }
  if (navigator.clipboard?.writeText) {
    for (const button of document.querySelectorAll(".copy")) {
      const defaultLabel = button.textContent;
      button.hidden = false;
      button.addEventListener("click", async () => {
        const feedback = byId("copy-status");
        try {
          await navigator.clipboard.writeText(button.parentElement.querySelector("code").textContent);
          feedback.textContent = en ? "Command copied" : "Команда скопирована";
          button.textContent = en ? "Copied ✓" : "Скопировано ✓";
          setTimeout(() => { button.textContent = defaultLabel; }, 1800);
        } catch {
          feedback.textContent = en ? "Select and copy the command manually." : "Выделите и скопируйте команду вручную.";
        }
      });
    }
  }

  const readers = en
    ? ["Job filters", "Résumé visibility", "Application sorting", "Screening", "Search", "Experience", "First impression", "Profile"]
    : ["Фильтры вакансии", "Видимость резюме", "Сортировка откликов", "Отбор", "Поиск", "Стаж", "Первое впечатление", "Профиль"];
  const els = {
    visible: byId("sim-visible"),
    fresh: byId("sim-fresh"),
    area: byId("sim-area"),
    format: byId("sim-format"),
    verified: byId("sim-verified"),
    cutoff: byId("sim-cutoff"),
    waves: byId("sim-waves"),
    dilution: byId("sim-dilution"),
    atom: byId("sim-atom"),
    tenure: byId("sim-tenure"),
    valWaves: byId("val-waves"),
    valDilution: byId("val-dilution"),
    valAtom: byId("val-atom"),
    valTenure: byId("val-tenure"),
    outPush: byId("out-push"),
    outPull: byId("out-pull"),
    outCombined: byId("out-combined"),
    outWeakest: byId("out-weakest"),
    outLeverage: byId("out-leverage"),
    bars: byId("reader-bars"),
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

    return { scores, push, pull, combined, weakestId, bestId, bestDelta };
  }

  const bars = readers.map(name => {
    const row = document.createElement("div");
    const caption = document.createElement("span");
    caption.textContent = name;
    const bar = document.createElement("meter");
    bar.setAttribute("aria-label", name);
    const value = document.createElement("b");
    row.append(caption, bar, value);
    els.bars.append(row);
    return {bar, value};
  });
  function updateSimulator() {
    const state = computeState();
    const pct = value => Math.round(100 * value) + "%";
    els.valWaves.textContent = els.waves.value;
    els.valDilution.textContent = els.dilution.value;
    els.valAtom.textContent = els.atom.value;
    els.valTenure.textContent = els.tenure.value;
    els.outPush.textContent = pct(state.push);
    els.outPull.textContent = pct(state.pull);
    els.outCombined.textContent = pct(state.combined);
    bars.forEach(({bar, value}, index) => {
      bar.value = state.scores[index + 1];
      value.textContent = pct(bar.value);
    });
    els.outWeakest.textContent = (en ? "Lowest score · " : "Низший балл · ") + readers[state.weakestId - 1];
    els.outLeverage.textContent = state.bestDelta > 0
      ? (en ? "Largest potential gain · " : "Наибольший резерв · ") + readers[state.bestId - 1]
        + " (+" + (state.bestDelta * 100).toFixed(1) + (en ? " pp)" : " п. п.)")
      : "";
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
  const simulator = byId("simulator");
  simulator.addEventListener("input", updateSimulator);
  updateSimulator();
  simulator.hidden = false;
  if (location.hash === "#simulator") simulator.open = true;
})();
