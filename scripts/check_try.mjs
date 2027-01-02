// Run with node scripts/check_try.mjs. No network, browser or dependencies.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const page = readFileSync(new URL("../site/try.html", import.meta.url), "utf8");
const source = readFileSync(new URL("../site/try.js", import.meta.url), "utf8");
const nodes = new Map();
class Element {
  value = "";
  dataset = {};
  children = [];
  events = {};
  text = "";
  append(...children) { this.children.push(...children); }
  appendChild(child) { this.append(child); }
  setAttribute(k, v) { this[k] = v; }
  addEventListener(type, listener) { this.events[type] = listener; }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(" "); }
  set textContent(value) { this.text = value; this.children = []; }
}

function field(id) {
  assert.ok(page.includes('id="' + id + '"'), "Unknown control " + id);
  if (!nodes.has(id)) nodes.set(id, new Element());
  return nodes.get(id);
}
const salary = field("try-gross");
salary.value = page.match(/<input id="try-gross"[^>]*\bvalue="(\d+)"/)?.[1] || "";
field("try-salary-mode").value = "gross";
const vacancy = field("try-vacancy");
let extract;
runInNewContext(source.replace("function extractSkills(raw) {", "expose(extractSkills); function extractSkills(raw) {"), {
  expose(fn) { extract = fn; },
  document: { documentElement: new Element(), getElementById: field, createElement: () => new Element() },
  matchMedia: () => ({matches: false}),
  performance,
  FileReader: class { readAsText(file) { this.result = file.text; this.onload(); } },
});
const parity = JSON.parse(readFileSync(new URL("../tests/negation_parity_cases.json", import.meta.url), "utf8"));
assert.ok(parity.length >= 86);
for (const [text, expected] of parity) assert.deepEqual([...extract(text)], expected, text);
console.log("Negation parity:", parity.length);

function analyze(text) {
  vacancy.value = text;
  vacancy.events.input();
  field("try-run-btn").events.click();
  return field("try-results").textContent.replace(/[\s\u00a0\u202f]/gu, "");
}
function saved(value, currency = "RUB", validThrough = "2099-01-01") {
  const job = {"@type":"JobPosting", title:".NET", description:"C# и .NET", validThrough,
    baseSalary: {currency, value}};
  return '<script type="application/ld+json">' + JSON.stringify({"@graph":[job]}) + "</script>";
}

const file = field("try-resume-file");
file.files = [{text: "Создал сервис Python для обработки документов."},
  {text: "Создал сервис Python для обработки документов.\nВнедрил C# для внутренней системы."}];
await file.events.change();
assert.equal(field("try-resume").value.split("\n").length, 2);
const sparse = analyze("Вакансия с одним навыком Python для команды разработки.");
assert.doesNotMatch(sparse, /%совпадениенавыков/);
assert.match(sparse, /Малоданных/);
const result = analyze(saved({maxValue: 310000}));
assert.match(result, /310000/);
assert.match(result, /потолок/);
assert.doesNotMatch(analyze(saved({value: 7000}, "USD")), /310000/);
assert.doesNotMatch(analyze(saved({value: 900000, unitText:"YEAR"})), /900000/);
assert.match(analyze(saved({}, "RUR", "bad-date")), /проверитьсрок/i);
assert.match(analyze(saved({}, "RUR", "2020-01-01")), /истёксрок/i);
assert.doesNotMatch(analyze("от 120 000 до 190 000 ₽"), /потолок/);
assert.match(analyze("до 190000 ₽"), /потолок/);
assert.match(analyze("Укажите вашу текущую зарплату и предыдущий оклад"), /прошлогооклада|PayTransparency/i);
assert.match(analyze("серая зарплата и неофициальное оформление"), /серойзарплаты/i);
assert.match(analyze("ненормированный график и горящие дедлайны"), /переработок/i);
assert.doesNotMatch(analyze("Оклад 210 000 руб. на руки, премия до 90 000 ₽"), /потолок/);
field("try-resume").value = "• Участвовала в проекте миграции.\n• Мы разработали внутренний сервис.";
const coachRes = analyze("Нужен Python");
assert.match(coachRes, /Личнаяроль/);
const t0 = performance.now();
analyze('<script type="application/ld+json">'.repeat(5000));
analyze("<".repeat(20000));
assert.ok(performance.now() - t0 < 300, "Adversarial HTML exceeded 300ms");
const agentic = analyze("Нужен опыт с Model Context Protocol и LangGraph");
assert.match(agentic, /mcp/i);
assert.match(agentic, /orchestration/i);
const negatedSkills = analyze("Нужен Python и Docker. MCP не требуется. Без RAG.");
assert.match(negatedSkills, /python/i);
assert.match(negatedSkills, /docker/i);
assert.doesNotMatch(negatedSkills, /mcp/i);
assert.doesNotMatch(negatedSkills, /rag/i);
const dottedAndSplit = analyze("Нужны Python и Next.js, но MCP не требуется. Node.js без PHP и без Java. Нужны FastAPI и Docker, RAG и A2A не требуются.");
assert.match(dottedAndSplit, /python/i);
assert.match(dottedAndSplit, /next\.js/i);
assert.match(dottedAndSplit, /nodejs/i);
assert.match(dottedAndSplit, /fastapi/i);
assert.match(dottedAndSplit, /docker/i);
assert.doesNotMatch(dottedAndSplit, /mcp/i);
assert.doesNotMatch(dottedAndSplit, /php/i);
assert.doesNotMatch(dottedAndSplit, /java/i);
assert.doesNotMatch(dottedAndSplit, /rag/i);
assert.doesNotMatch(dottedAndSplit, /a2a/i);
const mixedList = analyze("Нужен Python, Java, C++ и C# не нужны.");
assert.match(mixedList, /python/i);
assert.doesNotMatch(mixedList, /java/i);
assert.doesNotMatch(mixedList, /c\+\+/i);
assert.doesNotMatch(mixedList, /c#/i);
const colonNeg = analyze("Обязательно: Python и Docker: не требуется высшее образование. Python (не требуется знание Java). Нужны Go, FastAPI, PHP is not required.");
assert.match(colonNeg, /python/i);
assert.match(colonNeg, /docker/i);
assert.match(colonNeg, /fastapi/i);
assert.doesNotMatch(colonNeg, /java/i);
assert.doesNotMatch(colonNeg, /php/i);
const conjAndAliasNeg = analyze("Нужен Python и не требуется MCP и RAG. Нужен Docker и Redis не требуется. PHP и Java не актуальны. Без Model Context Protocol.");
assert.match(conjAndAliasNeg, /python/i);
assert.match(conjAndAliasNeg, /docker/i);
assert.doesNotMatch(conjAndAliasNeg, /mcp/i);
assert.doesNotMatch(conjAndAliasNeg, /rag/i);
assert.doesNotMatch(conjAndAliasNeg, /redis/i);
assert.doesNotMatch(conjAndAliasNeg, /php/i);
assert.doesNotMatch(conjAndAliasNeg, /java/i);
const bezPair = analyze("Нужен Python, без RAG и MCP.");
assert.match(bezPair, /python/i);
assert.doesNotMatch(bezPair, /rag/i);
assert.doesNotMatch(bezPair, /mcp/i);
const aliasBoundaryAndNonSkill = analyze("Технический директор, copy paste, без бюрократии и Python, без Model Context Protocol и RAG.");
assert.match(aliasBoundaryAndNonSkill, /python/i);
assert.doesNotMatch(aliasBoundaryAndNonSkill, /яндексдирект/i);
assert.doesNotMatch(aliasBoundaryAndNonSkill, /mcp/i);
assert.doesNotMatch(aliasBoundaryAndNonSkill, /rag/i);
const tryEdgeMatrix = analyze(
  "Java не используется, нужен Python. Python не использовал, Docker знаю. " +
    "Не требуется знание PHP, Go и Rust. Нужен CrewAI, без LangGraph. " +
    "Без RAG и Model Context Protocol."
);
assert.match(tryEdgeMatrix, /python/i);
assert.match(tryEdgeMatrix, /docker/i);
assert.match(tryEdgeMatrix, /orchestration/i);
assert.doesNotMatch(tryEdgeMatrix, /java/i);
assert.doesNotMatch(tryEdgeMatrix, /php/i);
assert.doesNotMatch(tryEdgeMatrix, /rust/i);
assert.doesNotMatch(tryEdgeMatrix, /rag/i);
assert.doesNotMatch(tryEdgeMatrix, /mcp/i);
const singularHeadAndNoLead = analyze(
  "Опыт работы с Java и Go не требуется. Знание RAG и MCP не требуется. Docker and PHP is not required. Нужен Python."
);
assert.match(singularHeadAndNoLead, /python/i);
assert.doesNotMatch(singularHeadAndNoLead, /java/i);
assert.doesNotMatch(singularHeadAndNoLead, /rag/i);
assert.doesNotMatch(singularHeadAndNoLead, /mcp/i);
assert.doesNotMatch(singularHeadAndNoLead, /docker/i);
assert.doesNotMatch(singularHeadAndNoLead, /php/i);
salary.value = "350000";
salary.events.input();
assert.match(analyze(saved({minValue: 180000})), /350000/);
field("try-resume").value =
  "Разработал много сервисов и алгоритмов для внутренней аналитики.\n" +
  "Написал микросервис на Go и Docker для биллинга с 99.9% SLA.";
const draftOut = analyze("Требуется Go и Docker для высоконагруженного биллинга.");
const draftPart = draftOut.split("Чистыйчерновикписьмаповашимфактам")[1] || "";
assert.match(draftPart, /микросервис/i);
assert.doesNotMatch(draftPart, /многосервисов/i);
for (const presetId of ["preset-it", "preset-pm", "preset-risk"]) {
  field(presetId).events.click();
  assert.ok(field("try-results").textContent.length > 50, "Preset " + presetId + " produced empty output");
}
field("try-clear-btn").events.click();
assert.equal(salary.value, "");
console.log("OK: file merge, salary, vacancy changes, validity, presets, draft grounding and reset");
