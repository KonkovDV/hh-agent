(() => {
  "use strict";

  // Sync light/dark theme with index.html (strict CSP, zero inline styles)
  const root = document.documentElement;
  const themeBtn = document.getElementById("theme");
  const systemDark = matchMedia("(prefers-color-scheme: dark)");
  let preferredTheme;
  try { preferredTheme = localStorage.getItem("hh-theme"); } catch { /* ignore */ }
  function applyTheme() {
    const dark = preferredTheme ? preferredTheme === "dark" : systemDark.matches;
    root.dataset.theme = dark ? "dark" : "light";
    if (themeBtn) themeBtn.setAttribute("aria-pressed", String(dark));
  }
  applyTheme();
  if (themeBtn) {
    themeBtn.hidden = false;
    themeBtn.addEventListener("click", () => {
      preferredTheme = root.dataset.theme === "dark" ? "light" : "dark";
      applyTheme();
      try { localStorage.setItem("hh-theme", preferredTheme); } catch { /* ignore */ }
    });
  }
  systemDark.addEventListener?.("change", applyTheme);

  // Broad everyday + IT skill vocabulary for Russian hh.ru listings
  const KNOWN_SKILLS = [
    // Tech & Backend / Frontend / Mobile / DevOps
    "python", "fastapi", "django", "flask", "go", "java", "spring", "rust", "c++", "c#",
    "javascript", "typescript", "react", "vue", "angular", "next.js", "nodejs",
    "postgresql", "sql", "mysql", "mongodb", "redis", "kafka", "rabbitmq", "clickhouse", "elasticsearch",
    "docker", "kubernetes", "terraform", "ansible", "linux", "ci/cd", "git", "gitlab", "github",
    "pytorch", "tensorflow", "ml", "llm", "nlp", "pandas", "numpy", "spark", "airflow",
    "mcp", "a2a", "rag", "llm-agents", "orchestration",
    "pytest", "qa", "postman", "jmeter", "1с", "php", "laravel", "swift", "kotlin", "flutter",
    // Analytics, Product, Management, Marketing, Sales, HR, Design, Finance
    "excel", "power bi", "tableau", "bi", "a/b-тесты", "метрики", "unit-экономика",
    "agile", "scrum", "kanban", "jira", "confluence", "управление проектами", "roadmap", "custdev",
    "crm", "bitrix24", "amocrm", "b2b", "переговоры", "продажи", "воронка продаж",
    "seo", "smm", "яндекс директ", "таргет", "контент-маркетинг", "email-маркетинг",
    "figma", "ux", "ui", "дизайн-система",
    "подбор персонала", "hr", "онбординг", "кдп",
    "бухучёт", "бюджетирование", "финансовое моделирование", "договорная работа", "логистика"
  ];

  const ALIASES = {
    postgres: "postgresql",
    postgre: "postgresql",
    k8s: "kubernetes",
    "py ": "python",
    "node.js": "nodejs",
    "1c": "1с",
    "машинное обучение": "ml",
    "битрикс24": "bitrix24",
    "битрикс": "bitrix24",
    "амоцрм": "amocrm",
    "эксель": "excel",
    "powerbi": "power bi",
    "a/b": "a/b-тесты",
    "а/б": "a/b-тесты",
    "юнит-экономика": "unit-экономика",
    "тестирование": "qa",
    "рекрутинг": "подбор персонала",
    "кадровое делопроизводство": "кдп",
    "бухгалтерский учёт": "бухучёт",
    "бухгалтерский учет": "бухучёт",
    "финмодель": "финансовое моделирование",
    "директ": "яндекс директ",
    "mcp": "mcp",
    "model context protocol": "mcp",
    "a2a": "a2a",
    "agent-to-agent": "a2a",
    "agent2agent": "a2a",
    "rag": "rag",
    "retrieval-augmented generation": "rag",
    "retrieval augmented generation": "rag",
    "llm-agents": "llm-agents",
    "llm agents": "llm-agents",
    "ai agents": "llm-agents",
    "ai-agents": "llm-agents",
    "ии-агенты": "llm-agents",
    "агентские системы": "llm-agents",
    "orchestration": "orchestration",
    "agent orchestration": "orchestration",
    "оркестрация агентов": "orchestration",
    "langgraph": "orchestration",
    "crewai": "orchestration",
    "autogen": "orchestration",
  };

  // Clause grammar mirrored in nlp_guard.py and tested on the shared corpus.
  const boundaryRe = /[!?;()\n•]|\.(?=\s|$)|(?<![a-zа-яё0-9_])(?:но|однако|зато|а также|а|but|however)(?![a-zа-яё0-9_])/i;
  const joinRe = /^(?:,|,?\s*(?:и|или|and|or|nor|[&+\/]))$/i;
  const headRe = /(?<![a-zа-яё0-9_])(?:опыт(?:\s+работы)?(?:\s+с)?|знани[ея]|владени[ея]|experience(?:\s+(?:with|in))?|knowledge(?:\s+of)?)\s*:?$/i;
  const positiveRe = /(?<![a-zа-яё0-9_])(?:нуж(?:ен|н[аоы])|требу[a-zа-яё0-9_]*|обязател[a-zа-яё0-9_]*|желател[a-zа-яё0-9_]*|стек|знаю|stack|need|must have|required|preferred)\s*:?$/i;
  const prefixRe = /(?<![a-zа-яё0-9_])(?:не\s+(?:требу[a-zа-яё0-9_]*|потребу[a-zа-яё0-9_]*|нуж(?:ен|н[аоы])|использ[a-zа-яё0-9_]*|примен[a-zа-яё0-9_]*|актуал[a-zа-яё0-9_]*|име(?:ет|ют)\s+значения|работа[a-zа-яё0-9_]*|знаю|знаком[a-zа-яё0-9_]*|владею|пробовал[a-zа-яё0-9_]*|умею|изучал[a-zа-яё0-9_]*|сталкивал[a-zа-яё0-9_]*|писал[a-zа-яё0-9_]*|имею\s+опыта)|(?:(?:is|are)\s+not|isn['’]t|aren['’]t|not)\s+(?:required|needed|used|necessary)|no\s+longer\s+used|нет\s+(?:опыта|навыков|знани[йя])|без\s+(?:(?:коммерческ[a-zа-яё0-9_]*|глубок[a-zа-яё0-9_]*|предварительн[a-zа-яё0-9_]*|промышленн[a-zа-яё0-9_]*|практическ[a-zа-яё0-9_]*|прям[a-zа-яё0-9_]*|обязательн[a-zа-яё0-9_]*)\s+)?(?:опыта|знани[йя]|навыков|использован[a-zа-яё0-9_]*|применен[a-zа-яё0-9_]*)|без(?=\s+$)|отсутству[a-zа-яё0-9_]*\s+опыт[a-zа-яё0-9_]*|переписыва[a-zа-яё0-9_]*\s+с|отказыва[a-zа-яё0-9_]*\s+от|уходим\s+с|хочу\s+(?:изучить|освоить|попробовать)|планирую|without\s+(?:(?:prior|deep|commercial|hands-on|direct|previous)\s+)?(?:experience|knowledge|exposure|using|use)|without(?=\s+$)|no\s+(?:experience|knowledge|exposure)|not\s+(?:familiar|experienced|using)|never\s+(?:used|worked|tried)|(?:do\s+not|don['’]t)\s+use|neither)(?![a-zа-яё0-9_])[ \t:—–-]+(?:(?:[a-zа-яё0-9_]+)[ \t:—–-]+){0,3}$/i;
  const suffixRe = /^[ \t—–-]*(?:(?!(?:и|или|а|но|однако|зато|не|без|нуж(?:ен|н[аоы])|требу[a-zа-яё0-9_]*|обязател[a-zа-яё0-9_]*|желател[a-zа-яё0-9_]*|is|are|isn['’]t|aren['’]t|and|or|nor|but|however|not|no|without|need|required)(?![a-zа-яё0-9_]))[a-zа-яё]{1,20}[ \t—–-]+){0,2}?(не\s+(?:требу[a-zа-яё0-9_]*|потребу[a-zа-яё0-9_]*|нуж(?:ен|н[аоы])|использ[a-zа-яё0-9_]*|примен[a-zа-яё0-9_]*|актуал[a-zа-яё0-9_]*|име(?:ет|ют)\s+значения|работа[a-zа-яё0-9_]*|знаю|знаком[a-zа-яё0-9_]*|владею|пробовал[a-zа-яё0-9_]*|умею|изучал[a-zа-яё0-9_]*|сталкивал[a-zа-яё0-9_]*|писал[a-zа-яё0-9_]*|имею\s+опыта)|(?:(?:is|are)\s+not|isn['’]t|aren['’]t|not)\s+(?:required|needed|used|necessary)|no\s+longer\s+used)(?![a-zа-яё0-9_])/i;
  const inlineSingularRe = /(?:^|[^а-яёa-z])(?:и|and)\s+(?:не\s+(?:требуется|потребуется|нуж(?:ен|на|но)|используется|применяется)|(?:is\s+not|isn['’]t)\s+(?:required|needed|used|necessary))\s+$/i;
  const pluralRe = /(?:ются|нужны|актуальны|используем|применяем|имеют\s+значения)$|^(?:are|not|no longer)/i;
  const lookalikes = {"А": "A", "а": "a", "В": "B", "С": "C", "с": "c", "Е": "E", "е": "e", "Н": "H", "К": "K", "к": "k", "М": "M", "О": "O", "о": "o", "Р": "P", "р": "p", "Т": "T", "Х": "X", "х": "x", "У": "y"};
  const names = new Map(KNOWN_SKILLS.map(name => [name, name]));
  for (const [name, term] of Object.entries(ALIASES)) names.set(name.trim(), term);
  const choices = [...names.keys()].sort((a,b) => b.length-a.length)
    .map(name => name.replace(/[.*+?^$()|[\]\\]/g, "\\$&")).join("|");
  const mentionRe = new RegExp("(?<![a-zа-яё0-9_+#])(?:" + choices + ")(?![a-zа-яё0-9_+#])", "gi");

  const IMPLIES = {
    postgresql: ["sql"],
    mysql: ["sql"],
    clickhouse: ["sql"],
    fastapi: ["python"],
    django: ["python"],
    flask: ["python"],
    pytest: ["python", "qa"],
    kubernetes: ["docker"],
    typescript: ["javascript"],
    "next.js": ["react", "javascript"],
    pytorch: ["ml", "python"],
    tensorflow: ["ml", "python"],
    airflow: ["python", "sql"],
    "power bi": ["bi", "excel"],
    tableau: ["bi"],
    bitrix24: ["crm"],
    amocrm: ["crm"],
    scrum: ["agile"],
    kanban: ["agile"],
    "дизайн-система": ["figma", "ui"],
    mcp: ["llm-agents"],
    a2a: ["llm-agents"],
    orchestration: ["llm-agents"]
  };

  const DOMAINS = {
    backend: ["python", "fastapi", "django", "flask", "go", "java", "spring", "rust", "c++", "c#", "php", "nodejs"],
    frontend: ["javascript", "typescript", "react", "vue", "angular", "next.js"],
    mobile: ["swift", "kotlin", "flutter"],
    devops: ["docker", "kubernetes", "terraform", "ansible", "linux", "ci/cd", "gitlab", "github"],
    data_bi: ["pytorch", "tensorflow", "ml", "llm", "nlp", "rag", "mcp", "a2a", "llm-agents", "orchestration", "pandas", "numpy", "spark", "airflow", "clickhouse", "power bi", "tableau", "excel", "sql"],
    management: ["agile", "scrum", "kanban", "jira", "confluence", "управление проектами", "roadmap", "custdev", "unit-экономика"],
    sales_mkt: ["crm", "bitrix24", "amocrm", "b2b", "переговоры", "продажи", "seo", "smm", "яндекс директ", "таргет"],
    design_hr_fin: ["figma", "ux", "ui", "подбор персонала", "hr", "бухучёт", "1с", "финансовое моделирование"]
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
    { code: "PAYMENT_FROM_CANDIDATE", level: "HIGH", rx: /(оплат(?:ить|ите)\s+(?:рассмотрение|обучение|стажировку|медосмотр|форму)|предоплата\s+от\s+кандидата|переведите\s+на\s+карту|вступительный\s+взнос)/i, msg: "Запрос оплаты от кандидата — высокий риск мошенничества" },
    { code: "GREY_SALARY_RISK", level: "HIGH", rx: /(зп\s+в\s+конверт|сер[а-яё]+\s+зарплат|неофициальн[а-яё]*\s+оформлен|без\s+оформления)/i, msg: "Признак серой зарплаты или неофициального оформления" },
    { code: "UNPAID_OVERTIME", level: "HIGH", rx: /(переработк[а-яё]*|24\/7|ненормирован[а-яё]*\s+граф|горящ[а-яё]*\s+дедлайн|быть\s+на\s+связи\s+в\s+выходные)/i, msg: "Риск регулярных неоплачиваемых переработок и выгорания" },
    { code: "GHOST_RESERVE", level: "WARN", rx: /(кадровый\s+резерв|в\s+базу\s+резюме|набор\s+в\s+пул)/i, msg: "Похоже на набор в кадровый резерв, а не на открытую позицию" },
    { code: "SALARY_HISTORY_QUESTION", level: "WARN", rx: /(предыдущ[а-яё]*\s+(?:зарплат[а-яё]*|оклад[а-яё]*|доход[а-яё]*)|текущ[а-яё]*\s+(?:зарплат[а-яё]*|оклад[а-яё]*)|справк[а-яё]*\s+2-?ндфл\s+(?:до|для)\s+оффер|salary\s+history|current\s+(?:salary|compensation))/i, msg: "Запрос прошлого оклада / 2-НДФЛ до оффера — ориентируйтесь на бюджет роли (практика Pay Transparency)" }
  ];

  const PRESETS = {
    it: {
      resume:
        "Python Backend-разработчик, 4 года опыта, удалённо.\n" +
        "• Спроектировал платёжный сервис на Python, FastAPI и PostgreSQL (нагрузка 1200 RPS).\n" +
        "• Упаковал сервисы в Docker, настроил кэширование на Redis и пайплайны CI/CD в GitLab.\n" +
        "• Ускорил ключевой отчёт на 42% за счёт составного индекса PostgreSQL и асинхронных воркеров.",
      vacancy:
        "Python Backend-разработчик (FinTech), удалённо, 280 000 – 340 000 ₽ до вычета.\n" +
        "Требования: уверенный Python, FastAPI, PostgreSQL, SQL, Docker, Redis, опыт с Kafka.\n" +
        "Плюсом будет Kubernetes (на старте не требуется).",
      salary: "300000",
      mode: "gross",
      letter:
        "Здравствуйте! Спроектировал платёжный API на FastAPI и PostgreSQL с Redis и Docker, ускорил отчёты на 42% за счёт оптимизации индексов. Буду рад обсудить задачи интеграции."
    },
    pm: {
      resume:
        "Менеджер проектов / Продуктовый аналитик, 3,5 года.\n" +
        "• Внедрила CRM Bitrix24 в отделе продаж из 25 человек — сократила потери заявок на 31%.\n" +
        "• Построила дашборды выручки и воронки в Power BI и Excel, вела спринты в Jira и Scrum.\n" +
        "• Проводила CustDev-интервью с B2B-клиентами и формировала квартальный roadmap.",
      vacancy:
        "Руководитель проектов / Product Manager, гибрид или удалённо, 210 000 ₽ на руки.\n" +
        "Обязанности: управление проектами по Agile (Scrum/Kanban), ведение задач в Jira и Confluence, контроль метрик и unit-экономики, работа с CRM и SQL.\n" +
        "Опыт с A/B-тестами и Power BI будет преимуществом.",
      salary: "210000",
      mode: "net",
      letter:
        "С огромным интересом ознакомился с вашей вакансией! Я командный игрок, быстро обучаюсь и легко адаптируюсь, уверен, что мой богатый опыт работы внесёт значительный вклад в вашу динамично развивающуюся компанию."
    },
    risk: {
      resume:
        "Специалист по продажам и работе с клиентами, 2 года.\n" +
        "• Ведение B2B-клиентов в amoCRM, подготовка коммерческих предложений и переговоры.\n" +
        "• Выполнение плана продаж на 115% в течение 4 кварталов подряд.",
      vacancy:
        "Менеджер по работе с клиентами (кадровый резерв), 24 000 ₽.\n" +
        "Требования: продажи, переговоры, CRM, Excel.\n" +
        "Условия: неофициальное оформление на испытательный срок, ненормированный график 24/7. Перед выходом нужно оплатить обучение и корпоративную форму.",
      salary: "24000",
      mode: "gross",
      letter: ""
    }
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function extractSkills(raw) {
    const text = String(raw || "");
    const folded = text.replace(/[А-Яа-я]/g, ch => lookalikes[ch] || ch);
    const starts = new Map();
    for (const source of folded === text ? [text] : [text, folded]) {
      for (const match of source.matchAll(mentionRe)) {
        const start = match.index, end = start + match[0].length;
        if (source !== text && /[^\x00-\x7f]/.test(match[0])) continue;
        if (!starts.has(start) || starts.get(start).end < end)
          starts.set(start, {start, end, term: names.get(match[0].toLowerCase())});
      }
    }
    const spans = [];
    let stopPos = 0;
    for (const pos of Array.from(starts.keys()).sort((a, b) => a - b)) {
      if (pos >= stopPos) {
        const span = starts.get(pos);
        spans.push(span);
        stopPos = span.end;
      }
    }
    const found = new Set();
    for (let i = 0; i < spans.length; i++) {
      const first = i;
      const lead = text.slice(i ? spans[i-1].end : 0, spans[i].start).split(boundaryRe).at(-1);
      const positive = positiveRe.test(lead.trimEnd());
      const inline = inlineSingularRe.test(lead);
      let completed = false, suffixStart = first;
      while (i+1 < spans.length) {
        const gap = text.slice(spans[i].end, spans[i+1].start).trim();
        const more = i+2 < spans.length && joinRe.test(text.slice(spans[i+1].end, spans[i+2].start).trim());
        if (!joinRe.test(gap) || (inline && i === first && gap === "," && !more)) break;
        if (gap === ",") {
          if (completed || (positive && i === first)) suffixStart = i+1;
          completed = false;
        } else completed = true;
        i++;
      }
      if (prefixRe.test(lead)) continue;
      const suffix = text.slice(spans[i].end, spans[i+1]?.start).match(suffixRe);
      const pred = suffix ? suffix[1] : "";
      const barePair = !lead.trim() && completed && suffix && /^is/i.test(pred);
      const many = suffix && (barePair || headRe.test(lead.trimEnd()) || pluralRe.test(pred));
      const stop = suffix ? (many ? suffixStart : i) : i+1;
      for (let j = first; j < stop; j++) found.add(spans[j].term);
    }
    return Array.from(found).sort();
  }

  // Exported exact name kept for automated regression tests (tests/test_express_and_launch_v1120.py)
  function calcNetMonthly2026(grossMonthly) {
    const gross = Math.max(0, Number(grossMonthly) || 0);
    if (!gross) return { grossMonthly: 0, netMonthly: 0, effectiveRatePct: 0, annualGross: 0, annualNet: 0 };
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
      grossMonthly: Math.round(gross),
      netMonthly: Math.round(netAnnual / 12),
      effectiveRatePct: Number(((tax / annual) * 100).toFixed(2)),
      annualGross: Math.round(annual),
      annualNet: Math.round(netAnnual)
    };
  }

  function calcGrossFromNet2026(targetNetMonthly) {
    const target = Math.max(0, Number(targetNetMonthly) || 0);
    if (!target) return calcNetMonthly2026(0);
    const brackets = [
      [2400000, 0.13],
      [5000000, 0.15],
      [20000000, 0.18],
      [50000000, 0.20],
      [Infinity, 0.22]
    ];
    let remNet = target * 12;
    let grossAnnual = 0;
    let prevCap = 0;
    for (const [cap, rate] of brackets) {
      const keep = 1 - rate;
      if (cap === Infinity) {
        grossAnnual += remNet / keep;
        break;
      }
      const maxBandNet = (cap - prevCap) * keep;
      if (remNet <= maxBandNet) {
        grossAnnual += remNet / keep;
        break;
      }
      grossAnnual += cap - prevCap;
      remNet -= maxBandNet;
      prevCap = cap;
    }
    return calcNetMonthly2026(grossAnnual / 12);
  }

  function computeSalary(amount, mode) {
    return mode === "net" ? calcGrossFromNet2026(amount) : calcNetMonthly2026(amount);
  }

  function fmtRub(value) {
    return Math.round(value).toLocaleString("ru-RU") + " ₽";
  }

  // Parse pasted hh.ru page HTML via schema.org JobPosting + validThrough (ignores hidden template archive label)
  function postingTime(raw, deadline) {
    if (raw == null || raw === "") return null;
    if (typeof raw !== "string") return NaN;
    const s = raw.trim();
    const match = /^(\d{4}-\d{2}-\d{2})(?:[T ]((?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?)(Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)?)?$/.exec(s);
    if (!match || match[1].startsWith("0000")) return NaN;
    const date = new Date(match[1] + "T00:00:00Z");
    if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== match[1]) return NaN;
    if (!match[2]) return date.getTime() + (deadline ? 86399999 : 0);
    return Date.parse(match[1] + "T" + match[2] + (match[3] || "Z"));
  }

  function salaryAmount(raw) {
    if (typeof raw !== "number" && typeof raw !== "string") return null;
    const amount = Math.trunc(Number(raw));
    return Number.isSafeInteger(amount) && amount > 0 ? amount : null;
  }

  function stripHtmlLinear(raw) {
    const s = String(raw || "");
    const chunks = [];
    let inTag = false;
    let segStart = 0;
    for (let i = 0; i < s.length; i += 1) {
      const ch = s[i];
      if (ch === "<") {
        if (!inTag && i > segStart) chunks.push(s.slice(segStart, i));
        inTag = true;
        chunks.push(" ");
      } else if (ch === ">" && inTag) {
        inTag = false;
        segStart = i + 1;
        chunks.push(" ");
      }
    }
    if (!inTag && segStart < s.length) chunks.push(s.slice(segStart));
    return chunks.join("").replace(/\s+/g, " ").trim();
  }

  function extractLdJsonBlocks(src) {
    const blocks = [];
    const low = src.toLowerCase();
    let pos = 0;
    while (pos < src.length) {
      const openIdx = low.indexOf("<script", pos);
      if (openIdx === -1) break;
      const tagEnd = low.indexOf(">", openIdx + 7);
      if (tagEnd === -1) break;
      const nextChar = low[openIdx + 7];
      const isScriptTag = nextChar === " " || nextChar === "\t" || nextChar === "\n" || nextChar === "\r" || nextChar === ">";
      if (!isScriptTag) {
        pos = tagEnd + 1;
        continue;
      }
      const attrs = low.slice(openIdx + 7, tagEnd);
      const closeIdx = low.indexOf("</script", tagEnd + 1);
      if (closeIdx === -1) break;
      const closeEnd = low.indexOf(">", closeIdx + 8);
      if (closeEnd === -1) break;
      if (/type\s*=\s*["']application\/ld\+json(?:;[^"']*)?["']/.test(attrs)) {
        blocks.push(src.slice(tagEnd + 1, closeIdx));
      }
      pos = closeEnd + 1;
    }
    return blocks;
  }

  function tryExtractJobPostingHtml(rawInput) {
    const src = String(rawInput || "");
    const low = src.toLowerCase();
    const looksHtml = low.includes("<!doctype html") || /<html(?:\s|>|\/)/.test(low) || (low.includes("<script") && low.includes("application/ld+json"));
    if (!looksHtml) return null;
    let posting = null;
    for (const block of extractLdJsonBlocks(src)) {
      try {
        const obj = JSON.parse(block.trim());
        const stack = Array.isArray(obj) ? obj.slice() : [obj];
        for (let qi = 0; qi < stack.length; qi += 1) {
          const cur = stack[qi];
          if (!cur || typeof cur !== "object") continue;
          const t = cur["@type"];
          if (t === "JobPosting" || (Array.isArray(t) && t.includes("JobPosting"))) {
            posting = cur;
            break;
          }
          if (Array.isArray(cur["@graph"])) stack.push(...cur["@graph"]);
        }
        if (posting) break;
      } catch { /* ignore malformed block */ }
    }
    if (!posting) {
      return { isOpen: false, status: "CLOSED_NO_JSONLD" };
    }
    const validThrough = posting.validThrough ? String(posting.validThrough) : null;
    const deadline = postingTime(posting.validThrough, true);
    const posted = postingTime(posting.datePosted, false);
    const isExpired = deadline !== null && deadline < Date.now();
    const invalid = Number.isNaN(deadline) || Number.isNaN(posted) ||
      (!isExpired && deadline !== null && posted !== null && posted > deadline);
    const title = stripHtmlLinear(posting.title || "");
    const desc = stripHtmlLinear(posting.description || "");
    let salVal = null;
    let salFrom = null;
    let salTo = null;
    let currency = "RUR";
    if (posting.baseSalary && typeof posting.baseSalary === "object") {
      currency = String(posting.baseSalary.currency || "RUR").toUpperCase();
      const v = posting.baseSalary.value;
      const fields = v && typeof v === "object" ? v : {value: v};
      const unit = String(fields.unitText || posting.baseSalary.unitText || "MONTH").trim().toUpperCase();
      if (unit === "MONTH") {
        salFrom = salaryAmount(fields.minValue);
        salTo = salaryAmount(fields.maxValue);
        if (!salTo || !salFrom || salFrom <= salTo) salVal = salFrom || salTo || salaryAmount(fields.value);
      }
    }
    return {
      isOpen: !invalid && !isExpired,
      status: invalid ? "UNKNOWN_DATES" : isExpired ? "CLOSED_EXPIRED" : "OPEN",
      validThrough,
      text: (title + "\n" + desc).trim(),
      salary: salVal,
      ceilingOnly: salFrom == null && salTo != null,
      currency
    };
  }

  // Deterministic Zero-Fabrication STAR / CAR bullet coach in browser
  const STRONG_ACTION_RX = /(?:разработал|спроектировал|внедрил|запустил|автоматизировал|сократил|ускорил|построил|выстроил|заключил|согласовал|подготовил|реализовал|оптимизировал|пров[её]л|выполнил)/i;
  const BLURRED_ROLE_RX = /(?:^|\s)(?:участвовал[а-яё]*|принимал[а-яё]*\s+участие|мы\s+[а-яёa-z]+|в\s+составе\s+команды|занималс[яь]|осуществлял[а-яё]*|отвечал[а-яё]*\s+за)(?:\s|$|[.,;])/i;
  const GROUNDED_OUTCOME_RX = /(?:\b\d+(?:[.,]\d+)?\s*(?:мс|ms|сек|мин|ч|дн|раз|rps|чел|клиент|заяв|квартал|млн|тыс|₽|руб)|с\s+\d+\s*до\s+\d+|на\s+\d{1,2}(?:[.,]\d+)?%\s*(?:за\s+сч[её]т|благодаря|после))/i;
  const NAKED_PCT_RX = /\b\d{1,3}(?:[.,]\d+)?\s*%/;
  const METHOD_RX = /(?:за\s+сч[её]т|с\s+помощью|через|используя|на\s+базе|в\s+jira|в\s+power\s*bi|в\s+bitrix24|в\s+amocrm|индекс[а-яё]*|кэш[а-яё]*|пайплайн[а-яё]*)/i;

  function auditResumeBullets(resumeText) {
    const bullets = String(resumeText || "")
      .split(/\n+/)
      .map((s) => s.replace(/^[\s•\-–—*]+/, "").trim())
      .filter((s) => s.length >= 22);
    const items = [];
    let strongCount = 0;
    for (const line of bullets.slice(0, 8)) {
      const blurred = BLURRED_ROLE_RX.test(line);
      const strongVerb = STRONG_ACTION_RX.test(line);
      const grounded = GROUNDED_OUTCOME_RX.test(line);
      const method = METHOD_RX.test(line);
      const nakedPct = NAKED_PCT_RX.test(line) && !grounded && !method;
      if (blurred) {
        items.push({
          badge: "Личная роль",
          cls: "chip-miss",
          line,
          tip: "Размыт личный вклад («участвовал / занимался / мы»). Назовите то, что сделали лично вы."
        });
      } else if (nakedPct) {
        items.push({
          badge: "Уточнить замер",
          cls: "chip-info",
          line,
          tip: "Процент без контекста выглядит шаблонно — укажите исходную точку, период и за счёт чего получили эффект."
        });
      } else if (strongVerb && (grounded || method)) {
        strongCount += 1;
        items.push({
          badge: "Сильный CAR",
          cls: "chip-ok",
          line,
          tip: "Видны личное действие, предметная задача и проверяемый способ или итог."
        });
      } else {
        items.push({
          badge: "Добавить итог",
          cls: "chip-info",
          line,
          tip: "Добавьте реальный масштаб или практический результат задачи (без выдуманных цифр)."
        });
      }
    }
    return { total: items.length, strongCount, items };
  }

  function deduplicateResumeLines(rawText) {
    const seen = new Set();
    const kept = [];
    let removed = 0;
    for (const rawLine of String(rawText || "").split(/\r?\n/)) {
      const clean = rawLine.trim();
      if (!clean) {
        if (kept.length && kept[kept.length - 1] !== "") kept.push("");
        continue;
      }
      const normKey = clean.replace(/^[\s•\-–—*]+/, "").replace(/\s+/g, " ").toLowerCase();
      if (seen.has(normKey)) {
        removed += 1;
      } else {
        seen.add(normKey);
        kept.push(clean);
      }
    }
    return { text: kept.join("\n").trim(), removed };
  }

  function buildGroundedDraft(resumeText, exact, implied) {
    const lines = String(resumeText || "")
      .split(/\n+/)
      .map((s) => s.replace(/^[\s•\-–—*]+/, "").trim())
      .filter((s) => s.length >= 24 && s.length <= 220);
    const matched = exact.concat(implied);
    const matchedSet = new Set(matched);
    const factLines = lines
      .filter((line) => extractSkills(line).some((s) => matchedSet.has(s)))
      .slice(0, 2);
    const chosen = factLines.length ? factLines : lines.slice(0, 2);
    const skillsLine = matched.length
      ? "По ключевым задачам вакансии у меня есть практический опыт: " + matched.slice(0, 6).join(", ") + "."
      : "Ознакомился с требованиями роли и готов рассказать о релевантном опыте.";
    const parts = ["Здравствуйте!", skillsLine];
    if (chosen.length) {
      parts.push("Конкретные примеры из опыта:\n• " + chosen.join("\n• "));
    }
    parts.push("Буду рад обсудить задачи команды и уточнить детали на коротком звонке.");
    return parts.join("\n\n");
  }

  function updateCountersAndSalary() {
    const resEl = document.getElementById("try-resume");
    const vacEl = document.getElementById("try-vacancy");
    const salEl = document.getElementById("try-gross");
    const modeEl = document.getElementById("try-salary-mode");
    const cntRes = document.getElementById("cnt-resume");
    const cntVac = document.getElementById("cnt-vacancy");
    const liveSal = document.getElementById("try-salary-live");

    if (cntRes && resEl) {
      cntRes.textContent = resEl.value.trim().length + " символов · хранится только в этой вкладке";
    }
    if (cntVac && vacEl) {
      cntVac.textContent = vacEl.value.trim().length + " символов";
    }
    if (liveSal && salEl && modeEl) {
      const val = Number(salEl.value) || 0;
      if (val <= 0) {
        liveSal.textContent = "Укажите сумму, чтобы посчитать налог НДФЛ 13–22%";
      } else {
        const s = computeSalary(val, modeEl.value);
        liveSal.textContent =
          fmtRub(s.grossMonthly) + " gross → " + fmtRub(s.netMonthly) +
          " на руки/мес (эффективный НДФЛ " + s.effectiveRatePct + "%)";
      }
    }
  }

  const _NON_PAY_CLAUSE_RX = /(?:преми[а-яё]*|бонус[а-яё]*|дмс|обучени[а-яё]*|питани[а-яё]*|в\s+год|\/year|за\s+год|годов[а-яё]*|за\s+час|за\s+смену)/i;
  const _BASE_OR_LOWER_RX = /(?:^|\s)от\s+\d{2,3}|(?:^|[^a-zа-яё0-9_])(?:оклад|зарплат[а-яё]*|з\/п)\s*[:—-]?\s*(?:от\s+)?\d{2,3}|(?:^|\s)\d{2,3}(?:[\s_\u00a0\u202f]?\d{3})?\s*(?:к|k|тыс\.?)?\s*[-–—]\s*\d{2,3}/i;
  const _CEILING_CLAUSE_RX = /(?:^|\s)до\s+\d{2,3}(?:[\s_\u00a0\u202f]?\d{3})?\s*(?:к|k|тыс\.?)?\s*(?:₽|руб|р\.|rub|rur|на\s+руки|gross|net)/i;
  const _MAX_TEXT_ANALYZE_CHARS = 50000;

  function analyze() {
    const resumeText = document.getElementById("try-resume").value.trim().slice(0, _MAX_TEXT_ANALYZE_CHARS);
    const vacText = document.getElementById("try-vacancy").value.trim();
    const salaryInput = document.getElementById("try-gross");
    let salVal = Number(salaryInput.value) || 0;
    const salaryMode = document.getElementById("try-salary-mode");
    const letterText = document.getElementById("try-letter").value.trim();
    const out = document.getElementById("try-results");
    out.textContent = "";

    if (!resumeText && !vacText) {
      const emptyBox = el("div", "paper-flat");
      emptyBox.appendChild(
        el("p", "note", "Вставьте резюме и текст вакансии либо нажмите один из готовых примеров выше.")
      );
      out.appendChild(emptyBox);
      return;
    }

    const t0 = performance.now();
    const htmlParsed = tryExtractJobPostingHtml(vacText);
    if (htmlParsed && !htmlParsed.isOpen) {
      const warning = el("div", "paper-flat");
      const reason = htmlParsed.status === "CLOSED_EXPIRED"
        ? "Истёк срок публикации по validThrough (" + htmlParsed.validThrough + ")."
        : htmlParsed.status === "UNKNOWN_DATES"
          ? "Не удалось проверить срок публикации. Проверьте даты в исходном объявлении."
          : "В HTML не найден блок JobPosting. Статус вакансии неизвестен.";
      warning.appendChild(el("p", "alert-high", reason));
      warning.appendChild(el("p", "note", "Сверьте актуальную вакансию на сайте перед подготовкой отклика."));
      out.appendChild(warning);
      return;
    }
    const effectiveVacText = (htmlParsed ? htmlParsed.text : vacText).slice(0, _MAX_TEXT_ANALYZE_CHARS);
    if (!salaryInput.value && htmlParsed && htmlParsed.salary && ["RUR", "RUB"].includes(htmlParsed.currency)) {
      salVal = htmlParsed.salary;
      salaryInput.value = String(salVal);
      salaryInput.dataset.fromPosting = "true";
      salaryMode.value = /на\s+руки|(?:^|[^\w.])net\b/i.test(effectiveVacText) ? "net" : "gross";
      updateCountersAndSalary();
    }
    const resSkills = extractSkills(resumeText);
    const vacSkills = extractSkills(effectiveVacText);
    const resSet = new Set(resSkills);
    const impliedMap = new Map();
    for (const s of resSkills) {
      for (const imp of (IMPLIES[s] || [])) {
        if (!resSet.has(imp) && !impliedMap.has(imp)) impliedMap.set(imp, s);
      }
    }

    const exact = [];
    const implied = [];
    const missing = [];
    for (const req of vacSkills) {
      if (resSet.has(req)) exact.push(req);
      else if (impliedMap.has(req)) implied.push(req);
      else missing.push(req);
    }

    const ratio = vacSkills.length ? (exact.length + 0.75 * implied.length) / vacSkills.length : 0.5;
    const scorePct = Math.round(ratio * 100);
    const ndfl = computeSalary(salVal, salaryMode.value);

    const domainsHit = Object.entries(DOMAINS)
      .filter(([, vocab]) => vacSkills.some((s) => vocab.includes(s)))
      .map(([name]) => name);
    const aiInflated = vacSkills.length >= 15 || (vacSkills.length >= 12 && domainsHit.length >= 4);

    const flags = [];
    for (const rule of RED_FLAGS) {
      if (rule.rx.test(effectiveVacText)) flags.push({ level: rule.level, msg: rule.msg });
    }
    const payClauses = effectiveVacText
      .toLowerCase()
      .split(/[;\n,!?]+|\s+\+\s+|\s+и\s+/);
    const relevantPayClauses = payClauses.filter((c) => !_NON_PAY_CLAUSE_RX.test(c));
    const ceilingTextHit = relevantPayClauses.some((c) => _CEILING_CLAUSE_RX.test(c)) &&
      !relevantPayClauses.some((c) => _BASE_OR_LOWER_RX.test(c));
    if ((htmlParsed && htmlParsed.ceilingOnly) || ceilingTextHit) {
      flags.push({
        level: "WARN",
        msg: "Указан только потолок «до …» без нижней границы «от» — уточните гарантированный базовый оклад на старте."
      });
    }
    const mrotNow = new Date() >= new Date("2027-01-01T00:00:00Z")
      ? { year: 2027, rub: 28935, label: "28 935 ₽, 357-ФЗ" }
      : { year: 2026, rub: 27093, label: "27 093 ₽, 429-ФЗ" };
    if (ndfl.grossMonthly > 0 && ndfl.grossMonthly < mrotNow.rub) {
      flags.push({ level: "HIGH", msg: "Доход ниже МРОТ " + mrotNow.year + " (" + mrotNow.label + ")" });
    }
    if (aiInflated) {
      flags.push({
        level: "WARN",
        msg: "В описании " + vacSkills.length + " навыков из " + domainsHit.length + " доменов — похоже на автосгенерированный список; ориентируйтесь на 3–5 главных требований."
      });
    }

    const highFlags = flags.filter((f) => f.level === "HIGH");
    let folder = "Можно рассмотреть";
    let verdictClass = "verdict-warn";
    let barClass = "match-bar bar-warn";
    let explanation = "Есть совпадения, но стоит явно подсветить недостающий опыт или уточнить условия до отклика.";
    if (highFlags.length > 0) {
      folder = "Осторожно: есть серьёзные риски";
      verdictClass = "verdict-bad";
      barClass = "match-bar bar-bad";
      explanation = "Обнаружены красные флаги в условиях вакансии — лучше пропустить или жёстко проверить работодателя.";
    } else if (vacSkills.length < 2) {
      folder = "Мало данных";
      explanation = "Распознано меньше двух навыков. Сопоставьте требования с резюме вручную.";
    } else if (exact.length === 0 && implied.length === 0) {
      folder = "Не сейчас";
      verdictClass = "verdict-bad";
      barClass = "match-bar bar-bad";
      explanation = "Ключевые требования вакансии пока не отражены в тексте резюме.";
    } else if (ratio >= 0.72) {
      folder = "Подходит";
      verdictClass = "verdict-good";
      barClass = "match-bar";
      explanation = "Большинство распознанных навыков совпадает. Сверьте задачи и уровень ответственности с описанием.";
    } else if (ratio < 0.38) {
      folder = "Не сейчас";
      verdictClass = "verdict-bad";
      barClass = "match-bar bar-bad";
      explanation = "Слишком много пробелов по требованиям — лучше сфокусироваться на более близких ролях.";
    }

    const letterLow = letterText ? letterText.toLowerCase() : "";
    const slopHits = letterLow
      ? AI_SLOP.filter((p) => letterLow.includes(p))
      : [];
    const elapsedMs = Math.max(0.1, performance.now() - t0).toFixed(1);

    const shell = el("div", "res-shell");

    // 1. Big visual verdict banner
    const banner = el("div", "res-banner " + verdictClass);
    const bannerLeft = el("div");
    bannerLeft.appendChild(el("h2", "", "Прогноз папки ИИ hh.ru: «" + folder + "»"));
    bannerLeft.appendChild(el("p", "", explanation));
    banner.appendChild(bannerLeft);
    shell.appendChild(banner);
    if (vacSkills.length >= 2) {
      const bannerRight = el("div", "res-score-box");
      bannerRight.appendChild(el("span", "res-score-big", scorePct + "%"));
      bannerRight.appendChild(el("span", "res-score-sub", "совпадение навыков"));
      banner.appendChild(bannerRight);
      const bar = el("progress", barClass);
      bar.max = 100;
      bar.value = scorePct;
      bar.setAttribute("aria-label", "Процент совпадения навыков: " + scorePct + "%");
      shell.appendChild(bar);
    }
    if (ndfl.grossMonthly > 0 && mrotNow.year >= 2027) {
      shell.appendChild(el("p", "muted", "Проверен федеральный МРОТ (28 935 ₽, 357-ФЗ). " +
        "Ориентиры по региональным соглашениям на 2027 год (ст. 133.1 ТК РФ) — Москва 43 107 ₽, " +
        "Санкт-Петербург 33 550 ₽. Уточните применимость соглашения и районные коэффициенты."));
    }

    // 2. 3 KPI Cards
    const kpi = el("div", "kpi-grid");
    const k1 = el("div", "kpi-card");
    k1.appendChild(el("small", "", "Навыки из вакансии"));
    k1.appendChild(el("strong", "", (exact.length + implied.length) + " из " + vacSkills.length));
    k1.appendChild(el("span", "", "Точных: " + exact.length + " · смежных: " + implied.length + " · пробелов: " + missing.length));

    const k2 = el("div", "kpi-card");
    k2.appendChild(el("small", "", "Зарплата на руки (НДФЛ 13–22%)"));
    k2.appendChild(el("strong", "", ndfl.netMonthly > 0 ? fmtRub(ndfl.netMonthly) + "/мес" : "Не указана"));
    k2.appendChild(
      el(
        "span",
        "",
        ndfl.grossMonthly > 0
          ? "До вычета " + fmtRub(ndfl.grossMonthly) + " · ставка " + ndfl.effectiveRatePct + "% · " + fmtRub(ndfl.annualNet) + "/год"
          : "Укажите сумму выше для расчёта налога"
      )
    );

    const k3 = el("div", "kpi-card");
    k3.appendChild(el("small", "", "Риски и чистота письма"));
    k3.appendChild(el("strong", "", flags.length === 0 ? "Рисков не найдено" : "Найдено сигналов: " + flags.length));
    k3.appendChild(
      el(
        "span",
        "",
        letterText
          ? (slopHits.length ? "ИИ-штампов в письме: " + slopHits.length : "Письмо без шаблонных фраз")
          : "Шаблон письма готов ниже"
      )
    );
    kpi.append(k1, k2, k3);
    shell.appendChild(kpi);

    // 3. Skills breakdown + Risks & Actions side-by-side
    const detailGrid = el("div", "res-grid");

    const skillBox = el("div", "res-box");
    skillBox.appendChild(el("h3", "", "Разбор навыков по фактам"));
    if (vacSkills.length === 0) {
      skillBox.appendChild(el("p", "note", "Явных названий технологий или инструментов не распознано — добавьте больше конкретных требований из вакансии."));
    } else {
      const chipWrap = el("div", "chips");
      for (const s of exact) chipWrap.appendChild(el("span", "chip chip-ok", "✓ " + s));
      for (const s of implied) chipWrap.appendChild(el("span", "chip chip-info", "≈ " + s + " (через " + impliedMap.get(s) + ")"));
      for (const s of missing) chipWrap.appendChild(el("span", "chip chip-miss", "+ " + s));
      skillBox.appendChild(chipWrap);
      if (missing.length > 0) {
        skillBox.appendChild(
          el("p", "small", "Совет: если вы реально работали с навыками со знаком «+», опишите их в примерах задач в резюме, а не просто добавляйте в теги.")
        );
      }
    }

    const riskBox = el("div", "res-box");
    riskBox.appendChild(el("h3", "", "Предупреждения и следующие шаги"));
    if (flags.length > 0) {
      const ul = el("ul", "alert-list");
      for (const f of flags) {
        ul.appendChild(el("li", f.level === "HIGH" ? "alert-high" : "alert-warn", f.msg));
      }
      riskBox.appendChild(ul);
    } else {
      riskBox.appendChild(el("p", "note", "Красных флагов в описании вакансии не обнаружено."));
    }

    if (letterText && slopHits.length > 0) {
      riskBox.appendChild(el("p", "small alert-warn", "Найдены шаблонные фразы в письме: «" + slopHits.join("», «") + "». Лучше заменить их 1–2 конкретными результатами."));
    }

    const actions = [];
    if (highFlags.length > 0) {
      actions.push("Не отправляйте предоплату и уточните официальное оформление по ТК РФ до собеседования.");
    } else if (ratio >= 0.72) {
      actions.push("Перед откликом нажмите «Поднять в поиске» на hh.ru, чтобы резюме было свежим.");
    }
    if (missing.length > 0) {
      actions.push("Проверьте пробелы (" + missing.slice(0, 3).join(", ") + ") — укажите реальный опыт, если он есть.");
    }
    actions.push("Перечитайте черновик письма ниже, поправьте под себя и отправьте отклик на hh.ru вручную.");

    const actList = el("ol", "action-list");
    for (const step of actions.slice(0, 3)) actList.appendChild(el("li", "", step));
    riskBox.appendChild(actList);

    detailGrid.append(skillBox, riskBox);
    shell.appendChild(detailGrid);

    // 3b. SOTA 2026 STAR / CAR Bullet & Personal-Role Coach
    const coach = auditResumeBullets(resumeText);
    if (coach.total > 0) {
      const coachBox = el("div", "coach-box");
      coachBox.appendChild(
        el(
          "h3",
          "",
          "Сила формулировок резюме (CAR / STAR): сильных " + coach.strongCount + " из " + coach.total
        )
      );
      const cList = el("ul", "coach-list");
      for (const item of coach.items) {
        const li = el("li");
        li.appendChild(el("span", "chip " + item.cls, item.badge));
        li.appendChild(el("span", "coach-quote", " «" + (item.line.length > 110 ? item.line.slice(0, 110) + "…" : item.line) + "»"));
        li.appendChild(el("span", "coach-tip", item.tip));
        cList.appendChild(li);
      }
      coachBox.appendChild(cList);
      shell.appendChild(coachBox);
    }

    // 4. Clean grounded cover letter helper
    const draftBox = el("div", "draft-box");
    const draftHead = el("div", "draft-head");
    draftHead.appendChild(el("h3", "", letterText && slopHits.length === 0 ? "Ваше письмо прошло проверку Anti-Slop" : "Чистый черновик письма по вашим фактам"));
    const draftTextValue = letterText && slopHits.length === 0 ? letterText : buildGroundedDraft(resumeText, exact, implied);
    const copyBtn = el("button", "btn sm", "Скопировать письмо");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(draftTextValue);
        copyBtn.textContent = "Скопировано ✓";
        setTimeout(() => { copyBtn.textContent = "Скопировать письмо"; }, 1800);
      } catch {
        copyBtn.textContent = "Выделите текст ниже";
      }
    });
    draftHead.appendChild(copyBtn);
    draftBox.appendChild(draftHead);
    draftBox.appendChild(el("div", "draft-text", draftTextValue));
    shell.appendChild(draftBox);

    // 5. Privacy footer
    const foot = el("div", "privacy-foot");
    foot.appendChild(el("span", "", "Посчитано локально в браузере за " + elapsedMs + " мс · сеть заблокирована (connect-src 'none')"));
    foot.appendChild(el("span", "", "Оценка эвристическая — решение всегда за вами"));
    shell.appendChild(foot);

    out.appendChild(shell);
  }

  function applyPreset(key) {
    const p = PRESETS[key] || PRESETS.it;
    document.getElementById("try-resume").value = p.resume;
    document.getElementById("try-vacancy").value = p.vacancy;
    document.getElementById("try-gross").value = p.salary;
    document.getElementById("try-gross").dataset.fromPosting = "true";
    document.getElementById("try-salary-mode").value = p.mode;
    document.getElementById("try-letter").value = p.letter;
    updateCountersAndSalary();
    analyze();
  }

  // Local-only multi-file reading & deduplication via FileReader (zero network calls)
  const fileInput = document.getElementById("try-resume-file");
  if (fileInput) {
    fileInput.addEventListener("change", async () => {
      const files = Array.from(fileInput.files || []);
      if (!files.length) return;
      const chunks = [];
      const existing = document.getElementById("try-resume").value.trim();
      if (existing) chunks.push(existing);
      for (const file of files.slice(0, 5)) {
        const txt = await new Promise((resolve) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result || ""));
          reader.onerror = () => resolve("");
          reader.readAsText(file, "utf-8");
        });
        if (txt.trim()) chunks.push(txt.trim());
      }
      const merged = deduplicateResumeLines(chunks.join("\n")).text.slice(0, 25000);
      document.getElementById("try-resume").value = merged;
      updateCountersAndSalary();
      if (document.getElementById("try-vacancy").value.trim()) analyze();
    });
  }

  const mergeBtn = document.getElementById("try-merge-btn");
  if (mergeBtn) {
    mergeBtn.addEventListener("click", () => {
      const area = document.getElementById("try-resume");
      const res = deduplicateResumeLines(area.value);
      area.value = res.text;
      updateCountersAndSalary();
      const cnt = document.getElementById("cnt-resume");
      if (cnt) {
        cnt.textContent =
          area.value.length + " символов · объединено (убрано повторов: " + res.removed + ")";
      }
      if (document.getElementById("try-vacancy").value.trim()) analyze();
    });
  }

  document.getElementById("preset-it").addEventListener("click", () => applyPreset("it"));
  document.getElementById("preset-pm").addEventListener("click", () => applyPreset("pm"));
  document.getElementById("preset-risk").addEventListener("click", () => applyPreset("risk"));
  document.getElementById("try-demo-btn").addEventListener("click", () => applyPreset("it"));
  document.getElementById("try-run-btn").addEventListener("click", analyze);
  document.getElementById("try-clear-btn").addEventListener("click", () => {
    document.getElementById("try-resume").value = "";
    document.getElementById("try-vacancy").value = "";
    document.getElementById("try-letter").value = "";
    document.getElementById("try-gross").value = "";
    document.getElementById("try-salary-mode").value = "gross";
    updateCountersAndSalary();
    const out = document.getElementById("try-results");
    out.textContent = "";
    const box = el("div", "paper-flat");
    box.appendChild(el("p", "note", "Поля очищены. Вставьте свой текст или нажмите любой готовый пример выше."));
    out.appendChild(box);
  });

  for (const id of ["try-resume", "try-vacancy", "try-gross", "try-salary-mode"]) {
    const node = document.getElementById(id);
    if (node) node.addEventListener("input", () => {
      const salary = document.getElementById("try-gross");
      if (id === "try-vacancy" && salary.dataset.fromPosting) salary.value = "";
      if (id === "try-gross" || id === "try-vacancy") delete salary.dataset.fromPosting;
      updateCountersAndSalary();
    });
    if (node) node.addEventListener("change", updateCountersAndSalary);
  }
  updateCountersAndSalary();
})();
