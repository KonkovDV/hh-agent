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
runInNewContext(source, {
  document: { documentElement: new Element(), getElementById: field, createElement: () => new Element() },
  matchMedia: () => ({matches: false}),
  performance,
  FileReader: class { readAsText(file) { this.result = file.text; this.onload(); } },
});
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
const agentic = analyze("Нужен опыт с Model Context Protocol и LangGraph");
assert.match(agentic, /mcp/i);
assert.match(agentic, /orchestration/i);
salary.value = "350000";
salary.events.input();
assert.match(analyze(saved({minValue: 180000})), /350000/);
field("try-clear-btn").events.click();
assert.equal(salary.value, "");
console.log("OK: file merge, salary, vacancy changes, validity and reset");
