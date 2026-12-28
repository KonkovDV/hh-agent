"""Элементы локальной репетиции. Данные попыток живут только на открытой странице."""

PREP_CSS = """
#panel-prep [hidden]{display:none}
#panel-prep .prep-controls{display:grid;grid-template-columns:minmax(0,2fr) minmax(150px,1fr) auto;
 gap:14px;align-items:end;margin-bottom:14px}
#panel-prep .prep-columns{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,7fr);gap:16px;align-items:start}
#panel-prep .card{min-width:0;overflow-wrap:anywhere;padding:18px}
#panel-prep details{margin-top:12px}
#panel-prep summary{cursor:pointer;font-weight:600;color:var(--accent)}
#panel-prep label{display:block;margin:8px 0}
#panel-prep ol,#panel-prep ul{padding-left:22px}
#panel-prep li{margin:6px 0}
#panel-prep input[type=checkbox],.jd-test input{width:auto;margin-right:7px;accent-color:var(--accent)}
#panel-prep .focus-topic{border-top:1px solid var(--border);padding:12px 0}
#panel-prep .focus-topic p{margin:5px 0}
#panel-prep .prompt{font-size:18px;line-height:1.4;font-weight:600;margin:14px 0}
#panel-prep textarea{font:14px/1.5 var(--sans);min-height:134px}
#panel-prep .next-probe{padding:10px 14px;border-left:3px solid var(--accent);background:var(--alt)}
#prep-result:empty,#prep-out:empty{display:none}
#prep-result{margin-top:18px;border-top:1px solid var(--border);padding-top:14px}
#prep-result h3{font-size:18px}
#panel-prep select{min-width:0;text-overflow:ellipsis}
#panel-prep .prep-source{white-space:pre-wrap;font-size:13px;margin:5px 0;color:var(--muted)}
@media(max-width:780px){#panel-prep .prep-controls,#panel-prep .prep-columns{grid-template-columns:minmax(0,1fr)}
 #panel-prep .prep-columns>section:last-child{grid-row:1}}
"""

PREP_HTML = """
<section id="panel-prep" class="panel">
  <h2>Тренировка перед собеседованием</h2>
  <p class="note">Выберите собеседника. Ответы остаются в этой вкладке и не добавляются в резюме.</p>
  <div class="card prep-controls">
    <div><label for="prep-vac-select">Вакансия</label><select id="prep-vac-select"></select>
      <details><summary>Найти по коду</summary><label for="prep-vac-id">Код вакансии</label>
      <input id="prep-vac-id" autocomplete="off"></details></div>
    <div><label for="prep-role">Тип встречи</label>
      <select id="prep-role"><option value="technical">Техническое интервью</option>
      <option value="hr">Разговор с рекрутером</option><option value="manager">Встреча с руководителем</option>
      <option value="ai">Инженерия ИИ · 6 задач</option></select></div>
    <button type="button" class="primary" id="btn-run-prep">Подготовить встречу</button>
  </div>
  <p id="prep-hint" role="status" class="note">Если список пуст, добавьте вакансию на вкладке «Вакансии».</p>
  <div id="prep-session" class="prep-columns" hidden>
    <section class="card" id="prep-brief" aria-label="План встречи"></section>
    <section class="card">
      <div class="note" id="prep-progress"></div>
      <label for="mock-q-select">Вопрос для тренировки</label><select id="mock-q-select"></select>
      <div id="prep-question"></div>
      <label for="mock-answer">Ваш ответ</label>
      <textarea id="mock-answer" maxlength="6000" autocomplete="off" spellcheck="false"
        placeholder="Опишите задачу, своё решение и то, как вы проверяли результат."></textarea>
      <div class="row"><button type="button" class="primary" id="btn-eval-mock">Разобрать ответ</button>
        <button type="button" id="prep-next">Следующий вопрос</button>
        <button type="button" id="prep-clear">Очистить попытки</button></div>
      <section id="prep-result" aria-live="polite"></section>
      <p class="note">Оценка отражает признаки в тексте. Она не подтверждает навык, должность и вероятность найма.</p>
    </section>
  </div>
"""

PREP_JS = """
  const prepNode = id => document.getElementById(id);
  let prepEpoch = 0;
  const attempts = new Map();
  const answers = new Map();
  function resetPrep() {
    prepEpoch++;
    lastPrepPack = null;
    attempts.clear(); answers.clear();
    prepNode("prep-session").hidden = true;
    prepNode("mock-answer").value = "";
    for (const id of ["mock-q-select","prep-brief","prep-question","prep-result","prep-progress"]) {
      prepNode(id).replaceChildren();
    }
    prepNode("btn-run-prep").disabled = false;
    prepNode("btn-eval-mock").disabled = false;
    prepNode("prep-hint").textContent = "Выберите вакансию и тип встречи.";
  }
  function prepList(parent, items, kind) {
    const list = el(kind || "ul");
    items.forEach(item => list.appendChild(el("li", "", item)));
    parent.appendChild(list);
    return list;
  }
  function prepDetails(parent, name) {
    const details = el("details");
    details.appendChild(el("summary", "", name));
    parent.appendChild(details);
    return details;
  }
  function drawBrief(pack) {
    const box = prepNode("prep-brief"), brief = pack.brief;
    box.replaceChildren(el("h3", "", pack.vacancy_title), el("div", "note", pack.employer_name + " · " + brief.role_name));
    if (brief.history.length) box.appendChild(el("p", "note", brief.history.join(" → ")));
    box.appendChild(el("h3", "", "Что подготовить"));
    brief.priorities.forEach(p => {
      const area = el("div", "focus-topic");
      area.append(el("strong", "", p.topic), el("p", "note", p.status), el("p", "", p.question));
      const source = prepDetails(area, "Основание");
      source.appendChild(el("p", "prep-source", "Вакансия · " + p.source));
      pack.star_stories.filter(s => p.fact_ids.includes(s.fact_id)).forEach(s => {
        source.appendChild(el("p","prep-source",(sourceLabels[s.verification_level] || "Резюме") + " · " + s.result));
      });
      box.appendChild(area);
    });
    prepList(prepDetails(box,"Возможные возражения"), brief.objections);
    const checks = prepDetails(box,"Вопросы работодателю · " + brief.hypotheses.length);
    checks.appendChild(el("p","note","Это предположения для проверки. Отметьте вопросы, которые добавите в план."));
    const agenda = prepDetails(box,"Ваш план разговора");
    const agendaList = prepList(agenda, brief.agenda,"ol");
    const selected = new Map();
    brief.hypotheses.forEach((h,i) => {
      const option = el("label"), cb = el("input");
      cb.type = "checkbox";
      option.append(cb,document.createTextNode(h.question), el("div","note",h.basis));
      checks.appendChild(option);
      cb.addEventListener("change",() => {
        if (cb.checked) {
          const li = el("li","",h.question);
          agendaList.insertBefore(li,agendaList.lastElementChild);
          selected.set(i,li); agenda.open = true;
        } else {
          selected.get(i).remove(); selected.delete(i);
        }
      });
    });
    if (pack.salary_brief.talking_points.length) {
      prepList(prepDetails(box,"Условия и оплата"),pack.salary_brief.talking_points);
    }
    const trace = prepDetails(box, "Источники и время");
    prepList(trace, pack.trace.map(row => row.step + " · " + row.count + " · " + row.ms + " мс"));
    trace.appendChild(el("p","note","Локальная подготовка. Запросов к внешней модели и платных токенов нет."));
  }
  function drawQuestion() {
    if (!lastPrepPack) return;
    const id = prepNode("mock-q-select").value;
    const q = lastPrepPack.mock_questions.find(x => x.question_id === id);
    if (!q) return;
    const area = prepNode("prep-question");
    area.replaceChildren(el("div","prompt",q.question));
    prepList(prepDetails(area,"О чём стоит рассказать"),q.evaluation_rubric);
    const facts = lastPrepPack.star_stories.filter(s => q.anchor_fact_ids.includes(s.fact_id));
    if (facts.length) prepList(prepDetails(area,"Примеры из вашего резюме"),facts.map(s => s.result));
    if (q.category === "engineering_case") area.appendChild(el("p","note","Учебная ситуация. Объясните, как вы бы поступили."));
    prepNode("mock-answer").value = answers.get(id) || "";
    drawFeedback(id);
  }
  function drawFeedback(id) {
    const result = prepNode("prep-result"), history = attempts.get(id);
    prepNode("prep-progress").textContent = "Вопросов разобрано " + attempts.size + " из " +
       lastPrepPack.mock_questions.length + " · Попыток по теме " + (history ? history.count : 0);
    result.replaceChildren();
    if (!history) return;
    const {latest, prev} = history;
    result.appendChild(el("h3","", "Структура ответа · " + latest.score_10 + " из 10"));
    if (prev) result.appendChild(el("p","note","Предыдущая попытка — " + prev.score_10 + " из 10"));
    latest.signals.forEach((s,i) => {
      const now = s.found ? "Есть" : "Уточнить";
      const change = prev && prev.signals[i].found !== s.found ? (s.found ? " · добавлено" : " · пропущено") : "";
      result.appendChild(el("p",s.found ? "ok" : "warn",now + " · " + s.criterion + change));
    });
    result.appendChild(el("p","next-probe",latest.follow_up));
    if (latest.gaps.length > 1) prepList(prepDetails(result,"Что ещё проверить"),latest.gaps.slice(1));
    const retry = el("button","", "Уточнить и повторить");
    retry.type = "button";
    retry.addEventListener("click", () => prepNode("mock-answer").focus());
    result.appendChild(retry);
  }
  async function runPrepPack(vid) {
    switchTab("prep");
    resetPrep();
    if (!vid) { prepNode("prep-hint").textContent = "Сначала добавьте вакансию."; return; }
    const epoch = prepEpoch;
    prepNode("prep-vac-select").value = vid;
    prepNode("prep-vac-id").value = vid;
    prepNode("btn-run-prep").disabled = true;
    prepNode("prep-hint").textContent = "Собираем план…";
    try {
      const pack = await apiPost("/api/prep/pack", {vacancy_id:vid,interview_role:prepNode("prep-role").value});
      if (epoch !== prepEpoch) return;
      lastPrepPack = pack;
      drawBrief(pack);
      const questions = prepNode("mock-q-select");
      pack.mock_questions.forEach((q,i) => {
        const opt = el("option","",(i+1) + ". " + q.topic);
        opt.value = q.question_id;
        questions.appendChild(opt);
      });
      prepNode("prep-hint").textContent = "План готов. Ответьте на вопрос и повторите попытку после разбора.";
      prepNode("prep-session").hidden = false;
      drawQuestion();
    } catch(e) {
      if (epoch === prepEpoch) prepNode("prep-hint").textContent = e.message;
    } finally { if (epoch === prepEpoch) prepNode("btn-run-prep").disabled = false; }
  }
  prepNode("prep-vac-id").addEventListener("input",resetPrep);
  prepNode("prep-role").addEventListener("change",resetPrep);
  prepNode("mock-q-select").addEventListener("change",drawQuestion);
  prepNode("mock-answer").addEventListener("input",e => answers.set(prepNode("mock-q-select").value,e.target.value));
  prepNode("prep-clear").addEventListener("click",() => {
    prepEpoch++; answers.clear(); attempts.clear();
    prepNode("btn-eval-mock").disabled = false;
    drawQuestion();
  });
  prepNode("prep-next").addEventListener("click",() => {
    const sel = prepNode("mock-q-select");
    if (!sel.options.length) return;
    sel.selectedIndex = (sel.selectedIndex+1)%sel.options.length;
    drawQuestion();
  });
  prepNode("btn-eval-mock").addEventListener("click", async () => {
    const epoch = prepEpoch, pack = lastPrepPack, id = prepNode("mock-q-select").value;
    const value = prepNode("mock-answer").value;
    if (!pack || !value.trim()) { prepNode("mock-answer").focus(); return; }
    const button = prepNode("btn-eval-mock");
    button.disabled = true;
    try {
      const res = await apiPost("/api/prep/evaluate", {vacancy_id:pack.vacancy_id,question_id:id,
        answer_text:value,interview_role:pack.brief.role, revision:pack.revision});
      if (epoch !== prepEpoch || answers.get(id) !== value) return;
      const history = attempts.get(id);
      attempts.set(id,{latest:res,prev:history && history.latest,count:history ? history.count+1 : 1});
      if (id === prepNode("mock-q-select").value) drawFeedback(id);
    } catch (e) { if(epoch === prepEpoch) prepNode("prep-hint").textContent = e.message; }
    finally { if (epoch === prepEpoch) button.disabled = false; }
  });
"""
