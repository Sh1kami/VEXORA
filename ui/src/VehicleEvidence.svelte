<script>
  let {evidence}=$props()
  const sections=[
    {key:'technical',title:'Технический тюнинг',unit:'ур.',cols:4},
    {key:'equipment',title:'Дополнительное оборудование',unit:'',cols:5},
    {key:'condition',title:'Состояние транспорта',unit:'%',cols:5}
  ]
  const display=(field,unit='')=>{
    const value=field?.value
    if(value===null||value===undefined)return 'Не распознано'
    if(typeof value==='boolean')return value?'Да':'Нет'
    if(unit==='$')return '$'+Number(value).toLocaleString('ru-RU')
    return String(value)+(unit==='%'?'%':unit?' '+unit:'')
  }
  const confidence=field=>field?.ocr_confidence===null||field?.ocr_confidence===undefined?'OCR —':'OCR '+Math.round(field.ocr_confidence)+'%'
  const position=cell=>'Ряд '+cell.row+' · позиция '+cell.column
</script>
<section class="vehicle-evidence" aria-label="Последнее наблюдение автомобиля">
  <div class="vehicle-heading"><div><span class="eyebrow">OCR · ДВА СОГЛАСОВАННЫХ КАДРА</span><h3>Последнее наблюдение автомобиля</h3></div><span class="evidence-badge">Предпросмотр</span></div>
  {#if evidence.observed_at}<p class="stamp">{new Date(evidence.observed_at).toLocaleString('ru-RU')}</p>{/if}
  <p class="muted">Это последний считанный видимый участок, а не текущий лот. Автомобиль не идентифицирован, названия неподписанных значков неизвестны. Данные не сохраняются и не участвуют в расчёте выгоды.</p>
  {#if evidence.kind==='visible_vehicle_condition'}
    {#each sections as section}
      <h4>{section.title}</h4>
      <div class="vehicle-grid" style:--cols={section.cols}>
        {#each evidence.sections?.[section.key]||[] as cell}
          <div class={["vehicle-cell",{unknown:cell.value===null,low:section.key==='condition'&&typeof cell.value==='number'&&cell.value<=25}]}>
            <small>{position(cell)}</small><strong>{display(cell,section.unit)}</strong><span>{confidence(cell)}</span>
          </div>
        {/each}
      </div>
    {/each}
    {#if evidence.summary}
      <div class="vehicle-summary">
        <b>Считано: тюнинг {evidence.summary.technical_known}/4 · оборудование {evidence.summary.equipment_known}/6 · состояние {evidence.summary.condition_known}/10</b>
        <p>Оборудование: Да — {evidence.summary.equipment_yes}, Нет — {evidence.summary.equipment_no}.</p>
        {#if evidence.summary.condition_min_percent!==null}<p>Видимый диапазон состояния: {evidence.summary.condition_min_percent}–{evidence.summary.condition_max_percent}% · значений 25% или меньше: {evidence.summary.at_or_below_25_percent.length}.</p>{/if}
        <small>Это не общая оценка состояния, не оценка ремонта и не стоимость автомобиля.</small>
      </div>
    {/if}
  {:else if evidence.kind==='visible_vehicle_tuning'}
    <div class="vehicle-grid" style:--cols={2}>
      {#each [{title:'Доступных деталей',field:evidence.total_parts},{title:'Диски · счётчик',field:evidence.wheel_parts},{title:'Видимое начало подписи',field:evidence.visible_label_prefix},{title:'Видимый фрагмент модели',field:evidence.visible_model_fragment}] as item}
        <div class={["vehicle-cell",{unknown:item.field?.value===null}]}><small>{item.title}</small><strong>{display(item.field)}</strong><span>{confidence(item.field)}</span></div>
      {/each}
    </div>
    <p class="muted">{evidence.label_truncated?'Подпись в игре обрезана. ':''}Точный модельный ID, полный комплект и стоимость тюнинга не подтверждены.</p>
  {:else if evidence.kind==='visible_vehicle_prices'}
    <div class="vehicle-grid" style:--cols={2}>
      <div class="vehicle-cell"><small>Цена свалки · как показано</small><strong>{display(evidence.scrap_price,'$')}</strong><span>{confidence(evidence.scrap_price)}</span></div>
      <div class="vehicle-cell"><small>Цена за лот · предложение</small><strong>{display(evidence.lot_ask,'$')}</strong><span>{confidence(evidence.lot_ask)}</span></div>
    </div>
    <p class="muted">Цена свалки не является рыночной стоимостью, цена за лот не означает завершённую продажу. Это не сравнение с медианой или другим автомобилем.</p>
  {/if}
</section>
<style>
  .vehicle-evidence{border:1px solid var(--line,#ffffff25);border-radius:16px;padding:18px;margin:16px 0;min-width:0}
  .vehicle-heading{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;flex-wrap:wrap}
  .eyebrow{font-size:10px;letter-spacing:.09em;color:var(--accent,#80d9f4)}h3{margin:4px 0 0}h4{margin:16px 0 8px;font-size:14px}
  .stamp,.muted,.vehicle-summary small{font-size:12px;opacity:.78;overflow-wrap:anywhere}.stamp{margin:8px 0}
  .evidence-badge{border:1px solid var(--line);border-radius:999px;padding:6px 10px;font-size:12px}
  .vehicle-grid{display:grid;grid-template-columns:repeat(var(--cols,5),minmax(0,1fr));gap:7px}
  .vehicle-cell{min-width:0;display:flex;flex-direction:column;gap:5px;border:1px solid var(--line);border-radius:10px;padding:9px;background:var(--surface,#141725);overflow-wrap:anywhere}
  .vehicle-cell small,.vehicle-cell span{font-size:10px;opacity:.75}.vehicle-cell strong{font-size:14px;line-height:1.3}.vehicle-cell.unknown strong{font-size:11px;opacity:.75}
  .vehicle-cell.low{border-color:#ad9156}.vehicle-cell.low strong{color:#f4d28f}
  .vehicle-summary{font-size:13px;border-top:1px solid var(--line);margin-top:14px;padding-top:12px}
  @media(max-width:480px){.vehicle-evidence{padding:10px}.vehicle-grid{gap:4px}.vehicle-cell{padding:5px}.vehicle-cell small,.vehicle-cell span{font-size:9px}.vehicle-cell strong{font-size:12px}.vehicle-cell.unknown strong{font-size:9px}}
</style>