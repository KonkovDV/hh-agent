"""Локальный журнал встреч и сравнение двух групп откликов."""

MEETINGS_HTML = """
<section class="panel" id="panel-meetings">
  <h2>Встречи и предложения</h2>
  <p class="note">Записи сохраняются в вашей базе. Не указывайте контакты, секреты или сведения под NDA.</p>
  <details class="card" id="meeting-editor"><summary>Добавить или изменить встречу</summary>
    <form id="meeting-form" autocomplete="off">
      <label>Вакансия<select id="meeting-vac" required></select></label>
      <div class="grid">
        <label>Этап<select id="meeting-stage"><option value="hr">Рекрутер</option>
          <option value="technical">Техническое интервью</option><option value="manager">Руководитель</option>
          <option value="offer">Условия оффера</option></select></label>
        <label>Начало по местному времени<input type="datetime-local" id="meeting-start" required></label>
        <label>Минут<input type="number" id="meeting-minutes" value="45" min="5" max="480" required></label>
      </div>
      <div id="meeting-fields" class="grid"></div>
      <button type="submit" class="primary" id="meeting-save">Сохранить</button>
      <button type="button" id="meeting-reset">Отменить</button>
    </form>
  </details>
  <p class="note">Календарь .ics содержит этап и время. Компания и ваши заметки остаются в панели. Пересечения отмечены в списке.</p>
  <div id="meeting-status" role="status"></div><div id="meeting-table"></div>
  <h2>Где меняется отклик работодателей</h2>
  <p>Сравните два периода или два резюме. Для каждой строки считайте уникальные случаи из одной группы с одинаковым сроком наблюдения. Неизвестное оставьте пустым.</p>
  <form id="funnel-form" class="card">
    <div id="funnel-fields" class="grid"></div><button class="primary">Сравнить</button>
  </form>
  <div id="funnel-output" aria-live="polite"></div>
  <p class="note">Ввод не сохраняется. Диапазон рядом с долей — приближённый 95% интервал Уилсона.
   Повторные показы одному человеку и разные вакансии ограничивают сравнимость. Разница не объясняет причину.</p>
</section>
"""

MEETINGS_JS = """
  const mn = id => document.getElementById("meeting-" + id);
  const notes = {pay:"Доход и условия", tasks:"Первые задачи", team:"Команда, процессы и нагрузка",
                 impression:"Мои впечатления", clarify:"Что уточнить у компании"};
  Object.entries(notes).forEach(([key,title]) => {
    const label = el("label","",title), input = el("textarea");
    input.maxLength=1000; input.id="meeting-"+key; input.rows=2;
    label.appendChild(input); mn("fields").appendChild(label);
  });
  let editing = null;
  let meetingsEpoch = 0;
  function editMeeting(entry) {
    editing = entry;
    const form = mn("form");
    form.reset();
    mn("vac").disabled = !!entry;
    if (entry) {
      const date = new Date(entry.start);
      mn("start").value = new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
      ["stage","minutes",...Object.keys(notes)].forEach(k => mn(k).value=entry[k]);
      mn("vac").value=entry.vacancy_id;
    }
    mn("editor").open = !!entry;
    if (entry) mn("start").focus();
  }
  function meetingTable(rows) {
    const box = mn("table");
    box.replaceChildren();
    if (!rows.length) { box.textContent="В календаре пока нет встреч."; return; }
    const table = el("table"), head = el("tr");
    table.appendChild(head);
    ["Встреча",...Object.values(notes),"Действия"].forEach(name=>head.appendChild(el("th","",name)));
    for (const m of rows) {
      const tr = el("tr"), cell = el("td");
      const role = Array.from(mn("stage").options).find(o=>o.value===m.stage);
      cell.append(el("strong","",m.employer_name),el("div","",m.title),
        el("div","",(role ? role.textContent : m.stage) + " · " + new Date(m.start).toLocaleString("ru-RU") + " · " + m.minutes + " мин"));
      if (m.overlap) cell.appendChild(el("strong","warn","Пересечение по времени"));
      tr.appendChild(cell);
      Object.keys(notes).forEach(k=>tr.appendChild(el("td","",m[k] || "—")));
      const actions = el("td");
      for (const title of ["Изменить",".ics","Удалить"]) {
        const btn = el("button","sm",title);
        btn.addEventListener("click",()=>{
          if (title==="Изменить") editMeeting(m);
          if (title==="Удалить" && window.confirm("Удалить встречу вместе с заметками?"))
            loadMeetings({action:"delete",id:m.id,revision:m.revision,vacancy_id:m.vacancy_id});
          if (title===".ics") {
            const url=URL.createObjectURL(new Blob([m.calendar],{type:"text/calendar;charset=utf-8"}));
            const a=el("a"); a.href=url; a.download="meeting-"+m.id+".ics"; a.click();
            setTimeout(()=>URL.revokeObjectURL(url),1000);
          }
        });
        actions.appendChild(btn);
      }
      tr.appendChild(actions); table.appendChild(tr);
    }
    box.appendChild(table);
  }
  async function loadMeetings(request={action:"list"}) {
    const epoch=++meetingsEpoch;
    mn("save").disabled=true;
    try {
      const result=await apiPost("/api/meetings",request);
      if (epoch!==meetingsEpoch) return;
      if(request.action==="save" || (request.action==="delete" && editing && editing.id===request.id)) editMeeting(null);
      meetingTable(result.meetings);
      mn("status").textContent="";
    } catch (e) { if(epoch===meetingsEpoch) mn("status").textContent=e.message; }
    finally { if(epoch===meetingsEpoch) mn("save").disabled=false; }
  }
  mn("reset").addEventListener("click",()=>editMeeting(null));
  mn("form").addEventListener("submit",ev=>{
    ev.preventDefault();
    const start=new Date(mn("start").value);
    if (!Number.isFinite(start.getTime())) return;
    const req={action:"save",start:start.toISOString(),minutes:Number(mn("minutes").value),
      stage:mn("stage").value,vacancy_id:editing ? editing.vacancy_id : mn("vac").value};
    if (editing) {req.id=editing.id;req.revision=editing.revision;}
    Object.keys(notes).forEach(k=>req[k]=mn(k).value);
    loadMeetings(req);
  });
  const counts={impressions:"Показы резюме",opens:"Открытия из этих показов",inbound:"Входящие приглашения после открытия",
                sent:"Отправленные отклики",replies:"Отклики с ответом",interviews:"Процессы с интервью",offers:"Из них с оффером"};
  const groups=["A","B"].map(name=>{
    const group=el("fieldset"), inputs={};
    group.appendChild(el("legend","","Группа "+name));
    Object.entries(counts).forEach(([key,label])=>{
      const field=el("label","",label), input=el("input");
      input.type="number"; input.min=0;input.max=1000000000; input.step=1; inputs[key]=input;
      field.appendChild(input);group.appendChild(field);
    });
    document.getElementById("funnel-fields").appendChild(group);
    return inputs;
  });
  document.getElementById("funnel-form").addEventListener("submit",async ev=>{
    ev.preventDefault();
    const samples=groups.map(inputs=>Object.fromEntries(Object.entries(inputs).map(([k,i])=>[k,i.value===""?null:Number(i.value)])));
    const out=document.getElementById("funnel-output");
    const pct=n=>(n*100).toLocaleString("ru-RU",{maximumFractionDigits:2})+"%";
    out.replaceChildren();
    try {
      const {stages}=await apiPost("/api/funnel/compare",{samples});
      for(const stage of stages) {
        const card=el("div","card");
        card.appendChild(el("strong","",stage.label));
        const parts=stage.samples.map((x,i)=>(i?"B":"A")+" · "+(x?pct(x.rate)+" ("+x.interval.map(pct).join("–")+")":"нет данных"));
        if(stage.delta_pp!=null)parts.push("B − A = "+stage.delta_pp+" п. п.");
        card.append(el("p","",parts.join("   /   ")),el("p","note",stage.hint));
        out.appendChild(card);
      }
    } catch(e) {out.textContent=e.message;}
  });
"""

MEETINGS_CSS = """
#meeting-table{overflow-x:auto}
#meeting-table td,#meeting-table th{text-align:left;vertical-align:top;padding:10px;min-width:145px;
 max-width:260px;white-space:pre-wrap;overflow-wrap:anywhere;border-bottom:1px solid var(--border)}
#meeting-table td:first-child{min-width:210px}
#panel-meetings label{display:block;margin:10px 0}
#panel-meetings textarea{min-height:70px}
#panel-meetings summary{cursor:pointer;font-weight:600}
#panel-meetings fieldset{min-width:0;border:1px solid var(--border)}
"""
