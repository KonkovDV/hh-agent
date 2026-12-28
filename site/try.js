(() => {
  "use strict";

  const KNOWN_SKILLS = [
    "python", "fastapi", "django", "flask", "go", "java", "spring", "rust", "c++", "c#",
    "javascript", "typescript", "react", "vue", "angular", "next.js", "nodejs",
    "postgresql", "sql", "mysql", "mongodb", "redis", "kafka", "rabbitmq", "clickhouse", "elasticsearch",
    "docker", "kubernetes", "terraform", "ansible", "linux", "ci/cd", "git", "gitlab", "github",
    "pytorch", "tensorflow", "ml", "llm", "nlp", "pandas", "numpy", "spark", "airflow",
    "pytest", "jmeter", "postman", "1с", "php", "laravel", "swift", "kotlin", "flutter"
  ];

  const ALIASES = {
    postgres: "postgresql",
    "postgre": "postgresql",
    k8s: "kubernetes",
    "py": "python",
    ts: "typescript",
    js: "javascript",
    "node.js": "nodejs",
    "1c": "1с",
    "машинное обучение": "ml"
  };

  const IMPLIES = {
    postgresql: ["sql"],
    mysql: ["sql"],
    clickhouse: ["sql"],
    fastapi: ["python"],
    django: ["python"],
    flask: ["python"],
    pytest: ["python"],
    kubernetes: ["docker"],
    typescript: ["javascript"],
    "next.js": ["react", "javascript"],
    pytorch: ["ml", "python"],
    tensorflow: ["ml", "python"],
    airflow: ["python", "sql"]
  };

  const DOMAINS = {
    backend: ["python", "fastapi", "django", "flask", "go", "java", "spring", "rust", "c++", "c#", "php", "nodejs"],
    frontend: ["javascript", "typescript", "react", "vue", "angular", "next.js"],
    mobile: ["swift", "kotlin", "flutter"],
    devops: ["docker", "kubernetes", "terraform", "ansible", "linux", "ci/cd", "gitlab", "github"],
    data_ml: ["pytorch", "tensorflow", "ml", "llm", "nlp", "pandas", "numpy", "spark", "airflow", "clickhouse"],
    databases: ["postgresql", "sql", "mysql", "mongodb", "redis", "kafka", "rabbitmq", "elasticsearch"],
    erp: ["1с"]
  };

  const AI_SLOP = [
    "с огромным интересом ознакомился",
    "с большим интересом ознакомился",
    "уникальная синергия",
    "динамично развивающаяся компания",
    "командный игрок",
    "стрессоустойчивый",
    "буду рад внести вклад",
    "готов внести значительный вклад",
    "идеальный кандидат",
    "идеально подхожу под ваши требования",
    "богатый опыт работы",
    "уверен, что мой опыт",
    "уверена, что мой опыт",
    "вдохновляет ваша миссия",
    "быстро обучаюсь и легко адаптируюсь",
    "надеюсь на плодотворное сотрудничество"
  ];

  const RED_FLAGS = [
    { code: "PAYMENT_FROM_CANDIDATE", level: "HIGH", rx: /(оплат(?:ить|ите)\s+(?:рассмотрение|обучение|стажировку|медосмотр|форму)|предоплата\s+от\s+кандидата|переведите\s+на\s+карту)/i, msg: "Запрос оплаты от кандидата (признак мошенничества)" },
    { code: "GREY_SALARY_RISK", level: "HIGH", rx: /(зп\s+в\s+конверт|сер\w+\s+зарплат|неофициальн\w*\s+оформлен)/i, msg: "Признак серой зарплаты или неофициального оформления" },
    { code: "UNPAID_OVERTIME", level: "HIGH", rx: /(переработк\w*|24\/7|ненормирован\w*\s+граф|горящ\w*\s+дедлайн)/i, msg: "Риск регулярных переработок и выгорания" },
    { code: "GHOST_RESERVE", level: "WARN", rx: /(кадровый\s+резерв|в\s+базу\s+резюме|набор\s+в\s+пул)/i, msg: "Похоже на набор в кадровый резерв, а не горящую роль" }
  ];

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function extractSkills(raw) {
    const text = " " + String(raw || "").toLowerCase() + " ";
    const found = new Set();
    const lines = text.split(/\n+/);
    for (const line of lines) {
      if (/(?:не\s+требуется|без\s+опыта|не\s+нужен)\b/i.test(line) && line.length < 90) continue;
      for (const [alias, canon] of Object.entries(ALIASES)) {
        if (line.includes(alias)) found.add(canon);
      }
      for (const skill of KNOWN_SKILLS) {
        const esc = skill.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        const rx = new RegExp("(^|[^a-zа-яё0-9_])" + esc + "([^a-zа-яё0-9_]|$)", "i");
        if (rx.test(line)) found.add(skill);
      }
    }
    return Array.from(found).sort();
  }

  function calcNetMonthly2026(grossMonthly) {
    const gross = Math.max(0, Number(grossMonthly) || 0);
    if (!gross) return { netMonthly: 0, effectiveRatePct: 0, annualGross: 0 };
    const annual = gross * 12;
    const brackets = [
      [2400000, 0.13],
      [5000000, 0.15],
      [20000000, 0.18],
      [50000000, 0.20],
      [Infinity, 0.22]
    ];
    let prev = 0;
    let tax = 0;
    for (const [limit, rate] of brackets) {
      if (annual <= prev) break;
      const chunk = Math.min(annual, limit) - prev;
      tax += chunk * rate;
      prev = limit;
    }
    const netAnnual = annual - tax;
    return {
      netMonthly: Math.round(netAnnual / 12),
      effectiveRatePct: Number(((tax / annual) * 100).toFixed(2)),
      annualGross: Math.round(annual)
    };
  }

  function analyze() {
    const resumeText = document.getElementById("try-resume").value.trim();
    const vacText = document.getElementById("try-vacancy").value.trim();
    const grossVal = Number(document.getElementById("try-gross").value) || 0;
    const letterText = document.getElementById("try-letter").value.trim();
    const out = document.getElementById("try-results");
    out.textContent = "";

    if (!resumeText && !vacText) {
      out.appendChild(el("p", "note", "Вставьте резюме и текст вакансии либо нажмите «Заполнить учебный пример»."));
      return;
    }

    const t0 = performance.now();
    const resSkills = extractSkills(resumeText);
    const vacSkills = extractSkills(vacText);
    const resSet = new Set(resSkills);
    const impliedSet = new Set();
    for (const s of resSkills) {
      for (const imp of (IMPLIES[s] || [])) {
        if (!resSet.has(imp)) impliedSet.add(imp);
      }
    }

    const exact = [];
    const implied = [];
    const missing = [];
    for (const req of vacSkills) {
      if (resSet.has(req)) exact.push(req);
      else if (impliedSet.has(req)) implied.push(req);
      else missing.push(req);
    }

    const ratio = vacSkills.length ? (exact.length + 0.75 * implied.length) / vacSkills.length : 0.5;
    const scorePct = Math.round(ratio * 100);
    let folder = "Можно рассмотреть";
    if (vacSkills.length >= 2 && exact.length === 0 && implied.length === 0) folder = "Не сейчас";
    else if (ratio >= 0.72) folder = "Подходит";
    else if (ratio < 0.38) folder = "Не сейчас";

    const domainsHit = Object.entries(DOMAINS)
      .filter(([, vocab]) => vacSkills.some((s) => vocab.includes(s)))
      .map(([name]) => name);
    const aiInflated = vacSkills.length >= 15 || (vacSkills.length >= 12 && domainsHit.length >= 4);

    const flags = [];
    for (const rule of RED_FLAGS) {
      if (rule.rx.test(vacText)) flags.push("[" + rule.level + "] " + rule.msg);
    }
    if (grossVal > 0 && grossVal < 27093) {
      flags.push("[HIGH] Указанный доход ниже МРОТ 2026 (27 093 ₽, 429-ФЗ)");
    }
    if (aiInflated) {
      flags.push("[INFO] В описании " + vacSkills.length + " технологий из " + domainsHit.length + " доменов — вероятна ИИ-автогенерация текста; фокусируйтесь на 3–5 главных требованиях.");
    }

    const slopHits = letterText
      ? AI_SLOP.filter((p) => letterText.toLowerCase().includes(p))
      : [];
    const ndfl = calcNetMonthly2026(grossVal);
    const elapsedMs = Math.max(0.1, performance.now() - t0).toFixed(1);

    const head = el("div", "verdict");
    head.appendChild(el("strong", "", "Прогноз папки ИИ hh.ru: «" + folder + "»"));
    head.appendChild(el("span", "mono", scorePct + "/100 · " + elapsedMs + " мс"));
    out.appendChild(head);

    const list = el("ul");
    list.appendChild(el("li", "", "Точные совпадения (" + exact.length + "): " + (exact.join(", ") || "нет")));
    list.appendChild(el("li", "", "Покрыто через граф смежных навыков (" + implied.length + "): " + (implied.join(", ") || "нет")));
    list.appendChild(el("li", "", "Пробелы в тексте резюме (" + missing.length + "): " + (missing.join(", ") || "нет")));
    if (grossVal > 0) {
      list.appendChild(el("li", "", "НДФЛ 2025–2026 (13–22%): " + grossVal.toLocaleString("ru-RU") + " ₽ gross ≈ " + ndfl.netMonthly.toLocaleString("ru-RU") + " ₽/мес на руки (эффективная ставка " + ndfl.effectiveRatePct + "%)"));
    }
    if (flags.length) {
      list.appendChild(el("li", "", "Риски и сигналы (" + flags.length + "): " + flags.join(" · ")));
    } else {
      list.appendChild(el("li", "", "Красные флаги вакансии: не обнаружены"));
    }
    if (letterText) {
      list.appendChild(
        el(
          "li",
          "",
          slopHits.length
            ? "Anti-Slop проверка письма: найдены ИИ-штампы (" + slopHits.join(", ") + ")"
            : "Anti-Slop проверка письма: штампы 2026 года не найдены (длина " + letterText.length + " симв.)"
        )
      );
    }
    out.appendChild(list);
  }

  function fillDemo() {
    document.getElementById("try-resume").value =
      "Senior Python Backend Developer, Москва, удалённо.\n" +
      "- Спроектировал и запустил платёжный API на Python, FastAPI и PostgreSQL.\n" +
      "- Настроил Docker-контейнеры, Redis-кэширование и CI/CD в GitLab.\n" +
      "- Сократил p95 ответа на 42% за счёт оптимизации индексов и асинхронных воркеров.";
    document.getElementById("try-vacancy").value =
      "Python Backend Developer (FinTech), удалённо, 280 000 – 340 000 ₽ gross.\n" +
      "Требования: Python, FastAPI, PostgreSQL, SQL, Docker, Redis, Kafka.\n" +
      "Опыт с Kubernetes будет плюсом (не требуется на старте).";
    document.getElementById("try-gross").value = "300000";
    document.getElementById("try-letter").value =
      "Здравствуйте! Спроектировал платёжный API на FastAPI и PostgreSQL с Redis и Docker, ускорил p95 на 42%. Могу подробнее рассказать о задачах интеграции.";
    analyze();
  }

  document.getElementById("try-demo-btn").addEventListener("click", fillDemo);
  document.getElementById("try-run-btn").addEventListener("click", analyze);
  document.getElementById("try-clear-btn").addEventListener("click", () => {
    document.getElementById("try-resume").value = "";
    document.getElementById("try-vacancy").value = "";
    document.getElementById("try-letter").value = "";
    const out = document.getElementById("try-results");
    out.textContent = "";
    out.appendChild(el("p", "note", "Поля очищены."));
  });
})();
