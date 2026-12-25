<script>
  import {request} from './api.js'
  import VehicleEvidence from './VehicleEvidence.svelte'
  let {server='',demo=false,local=false,connection=''}=$props()
  let monitorStatus=$state({state:'off',running:false,supported:false})
  let title=$state('Grand Theft Auto V'), marker=$state('Маркетплейс'), interval=$state(5), confirmed=$state(false)
  let header=$state({x:0,y:0,width:400,height:60})
  let rows=$state({x:0,y:100,width:800,height:500})
  let quoteMode=$state('full_ask')
  let vehicleMode=$derived(quoteMode.startsWith('vehicle_'))
  let regionLabel=$derived(({unit_table:'Название + Цена за 1 шт.',vehicle_condition:'Тюнинг, оборудование и состояние',vehicle_tuning:'Открытый список доступного тюнинга',vehicle_prices:'Цена свалки + Цена за лот'})[quoteMode]||'Названия и цены')
  let tooltipEnabled=$state(false), tooltip=$state({x:0,y:620,width:400,height:150})
  let error=$state(''), busy=$state(false), ready=false
  let calibrated=$state(false), localAlerts=$state(false)
  let discovered=$state(null), scanning=$state(false)
  async function scanWindows(){
    scanning=true;error=''
    try{
      const result=await request('/screen-monitor/windows')
      discovered=titles.filter(t=>result.titles?.includes(t))
      if(discovered.length===1){title=discovered[0];invalidate()}
    }catch(e){error=e.message}finally{scanning=false}
  }
  function invalidate(){confirmed=false;calibrated=false}
  function changeMode(){if(vehicleMode){tooltipEnabled=false;localAlerts=false}invalidate()}
  let validRegions=$derived([header,rows].every(r=>Number.isInteger(r.x)&&Number.isInteger(r.y)&&r.x>=0&&r.x<=8192&&r.y>=0&&r.y<=8192&&Number.isInteger(r.width)&&r.width>=32&&r.width<=3840&&Number.isInteger(r.height)&&r.height>=20&&r.height<=2160)&&header.width*header.height<=300000&&rows.width*rows.height<=3000000&&!(header.x<rows.x+rows.width&&rows.x<header.x+header.width&&header.y<rows.y+rows.height&&rows.y<header.y+header.height))
  const titles=['Grand Theft Auto V','Grand Theft Auto V Legacy','Grand Theft Auto V Enhanced','RAGE Multiplayer','RAGE MP','Majestic RP']
  const titleNames=['GTA V (обычная версия)','GTA V Legacy','GTA V Enhanced','RAGE Multiplayer','RAGE MP','Majestic RP']
  const markers=['Маркетплейс','Торговая площадка','Marketplace']
  const labels={off:'Выключено',waiting:'Ожидание окна',running:'Наблюдение',paused:'Приостановлено'}
  const dims=[['x','X'],['y','Y'],['width','Ширина'],['height','Высота']]
  let validTooltip=$derived(vehicleMode || !tooltipEnabled || ([tooltip.x,tooltip.y].every(v=>Number.isInteger(v)&&v>=0&&v<=8192)&&Number.isInteger(tooltip.width)&&tooltip.width>=32&&tooltip.width<=3840&&Number.isInteger(tooltip.height)&&tooltip.height>=20&&tooltip.height<=2160&&tooltip.width*tooltip.height<=300000&&[header,rows].every(a=>!(tooltip.x<a.x+a.width&&a.x<tooltip.x+tooltip.width&&tooltip.y<a.y+a.height&&a.y<tooltip.y+tooltip.height))))
  async function refresh(){
    try {
      monitorStatus=await request('/screen-monitor/status')
      if(!ready && (monitorStatus.hotkeys_config||monitorStatus.config)){
        const cfg=monitorStatus.hotkeys_config||monitorStatus.config
        ({title,marker,interval,header,rows}=cfg)
        if(cfg.tooltip){tooltip=cfg.tooltip;tooltipEnabled=true}
        localAlerts=Boolean(cfg.local_alerts)
        quoteMode=cfg.quote_mode||'full_ask'
        // Reloading does not grant new consent. Existing armed state is
        // shown accurately, but a new calibration requires confirmation.
        confirmed=calibrated=Boolean(monitorStatus.hotkeys_enabled)
      }
      ready=true
    } catch(e){if(!ready)error=e.message}
  }
  $effect(()=>{if(local&&!demo&&connection==='ready'){void refresh();const timer=setInterval(refresh,1500);return()=>clearInterval(timer)}})
  const payload=()=>({server,title,marker,interval,header,rows,confirmed,local_alerts:vehicleMode?false:localAlerts,tooltip:!vehicleMode&&tooltipEnabled?tooltip:null,quote_mode:quoteMode})
  async function shortcuts(enable){
    busy=true;error=''
    try{monitorStatus=await request('/screen-monitor/hotkeys',enable?'POST':'DELETE',enable?payload():undefined)}
    catch(e){error=e.message}finally{busy=false}
  }
  async function action(start){
    busy=true;error=''
    try{
      monitorStatus=await request('/screen-monitor/'+(start?'start':'stop'),'POST',start?payload():undefined,25000)
    }catch(e){error=e.message}finally{busy=false}
  }
</script>
<section class="screen-card">
  <div class="screen-head"><div><span class="eyebrow">ЛОКАЛЬНО • ТОЛЬКО ЧТЕНИЕ</span><h2>Наблюдение за маркетплейсом</h2></div><span class={"badge"+(monitorStatus.running?" active":"")}>{labels[monitorStatus.state]||'Выключено'}</span></div>
  <p>Распознаёт видимые цены или сведения об автомобиле только в выбранной области окна. Не управляет игрой, не покупает и не продаёт. Изображения не сохраняются и не отправляются.</p>
  <div class="notice">Риск санкций со стороны игры не исключён. Наблюдения OCR не подтверждают наличие товара. Проверьте цену самостоятельно.</div>
  {#if demo||!local||!monitorStatus.supported}
    <p>Функция доступна только в локальном приложении Windows вне демо-режима.</p>
  {:else}
    <fieldset disabled={monitorStatus.running||monitorStatus.hotkeys_enabled||busy}>
      <div class="step"><span>1</span><div><h3>Выберите, в каком окне играете</h3><p class="muted">Выберите свою версию GTA или название клиента. VEXORA проверяет точное название окна Windows и только когда игра на переднем плане. Можно проверить открытые игровые окна или выбрать название из списка вручную.</p>
        <button type="button" disabled={scanning} onclick={scanWindows}>{scanning?'Проверяем…':'Найти открытое игровое окно'}</button>
        {#if discovered!==null}<p class="muted" role="status">{discovered.length ? 'Найдены: '+discovered.map(t=>titleNames[titles.indexOf(t)]).join(', '):'Поддерживаемых окон не найдено. Запустите игру или выберите название вручную.'}</p>{/if}
        <label>Игра или клиент<select bind:value={title} onchange={invalidate}>{#each titles as item,i}<option value={item}>{titleNames[i]}{discovered?.includes(item)?' · открыто':''}</option>{/each}</select></label>
      </div></div>
      <div class="step"><span>2</span><div><h3>Откройте маркетплейс в игре</h3><p class="muted">Выберите надпись в верхней части торговой площадки, как она видна в игре. Это помогает не считывать другие экраны.</p>
        <label>Надпись на торговой площадке<select bind:value={marker} onchange={invalidate}>{#each markers as item}<option value={item}>{item}</option>{/each}</select></label>
      </div></div>
      <details class="calibration">
        <summary>3. Настроить области считывания (обязательно при первом запуске)</summary>
        <label>Как выглядит открытый экран рынка<select bind:value={quoteMode} onchange={changeMode}><option value="full_ask">Название и полная цена в одной строке</option><option value="unit_table">Карточка товара: Название и Цена за 1 шт. (таблица)</option><option value="vehicle_condition">Автомобиль: тюнинг, оборудование и состояние</option><option value="vehicle_tuning">Автомобиль: открытый список доступного тюнинга</option><option value="vehicle_prices">Автомобиль: цена свалки и цена за лот</option></select></label>
        {#if quoteMode==='unit_table'}<p>Выберите только две соседние колонки справа, включая заголовки «Название» и «Цена за 1 шт.». Не включайте ID, имена, Static продавцов и другие колонки. Цена сравнивается за одну единицу; полный размер лота не считывается.</p>{/if}
        {#if quoteMode==='vehicle_condition'}<p>Откройте карточку автомобиля вручную. В область B включите только три секции целиком: «Технический тюнинг», «Дополнительное оборудование» и «Состояние транспорта», с заголовками. Не включайте продавца, Static, номер, баланс или комментарий. Значки без подписей остаются неизвестными, значения отображаются по позиции.</p>
        {:else if quoteMode==='vehicle_tuning'}<p>Самостоятельно откройте «Доступный тюнинг». Область B — только содержимое этого окна с заголовком, количеством деталей и карточками, без фона с продавцом. Обрезанные или неуверенно распознанные названия не дополняются.</p>
        {:else if quoteMode==='vehicle_prices'}<p>В область B включите только «Цена свалки» и «Цена за лот» с одной полной строкой цен, начиная с колонки цены свалки (без имён продавца, Static и регистрационного номера). Это отображаемые цены, не рыночная стоимость и не продажа.</p>{/if}
        {#if vehicleMode}<div class="notice">Режим автомобиля — только предварительный просмотр по двум согласованным кадрам. Оценка выгоды, история продаж, уведомления и запись на диск здесь отключены. Разные снимки не связываются в один автомобиль.</div>{/if}
        <p>Укажите границы двух отдельных участков в пикселях относительно левого верхнего угла <b>внутренней части окна игры</b>. Открыть визуальный выбор или предварительно проверить OCR в этой версии пока нельзя.</p>
        <div class="guide" aria-label="Схема расположения областей, не снимок игры"><div class="guide-title">A · Надпись маркетплейса</div><div class="guide-row">B · {regionLabel}</div><small>Схема, не реальные координаты</small></div>
        <div class="regions">
          {#each [{name:'A · Надпись маркетплейса',region:header},{name:'B · '+regionLabel,region:rows}] as area}
            <div class="region"><strong>{area.name}</strong><div class="dimensions">{#each dims as [key,label]}<label>{label}{#if key==='x'} (слева){:else if key==='y'} (сверху){/if}<input type="number" min={key==='width'?32:key==='height'?20:0} max={key==='width'?3840:key==='height'?2160:8192} step="1" bind:value={area.region[key]} oninput={invalidate}></label>{/each}</div></div>
          {/each}
        </div>
        {#if !vehicleMode}<details class="timing">
          <summary>Всплывающая статистика продаж (необязательно)</summary>
          <p>Наведите курсор на график медианы в игре самостоятельно. Укажите отдельную область, где видны дата, «Ср. Цена» и «Продано». Эти данные предварительные и не используются для расчёта выгоды.</p>
          <label class="check"><input type="checkbox" bind:checked={tooltipEnabled} onchange={invalidate}>Считывать только указанную всплывающую подсказку</label>
          {#if tooltipEnabled}<div class="dimensions">{#each dims as [key,label]}<label>{label} подсказки<input type="number" min={key==='width'?32:key==='height'?20:0} max={key==='width'?3840:key==='height'?2160:8192} step="1" bind:value={tooltip[key]} oninput={invalidate}></label>{/each}</div>{/if}
        </details>{/if}
        <p class="muted">Пример: X = 100, Y = 50 означает 100 пикселей вправо и 50 вниз от угла окна. Подберите размеры под свой экран; участки не должны пересекаться.</p>
        {#if (!validRegions||!validTooltip)}<p role="alert">Проверьте размеры и убедитесь, что области не пересекаются.</p>{/if}
        <label class="check"><input type="checkbox" bind:checked={calibrated} disabled={(!validRegions||!validTooltip)} onchange={()=>{confirmed=false}}>Я настроил участки по экрану игры. Области не включают баланс, личные данные и другие экраны.</label>
        <details class="timing"><summary>Дополнительные настройки</summary><label>Как часто проверять экран (сек.)<input type="number" min="3" max="30" step="1" bind:value={interval}></label></details>
      </details>
      {#if monitorStatus.local_alerts_supported&&!vehicleMode}
        <label class="check"><input type="checkbox" bind:checked={localAlerts}>Показывать системные уведомления Windows о выгодных ценах (отдельный значок VEXORA в системном трее, без переключения из игры).</label>
      {/if}
      {#if !vehicleMode}<p class="muted">Если в игре медиана и число продаж появляются при наведении мыши, наведите её самостоятельно. Эта версия не управляет курсором и не считывает скрытые сведения. Для сравнения используются импортированные записи завершённых продаж; при недостатке данных уведомления не создаются.</p>{/if}
      <label class="check"><input type="checkbox" bind:checked={confirmed} disabled={!calibrated||(!validRegions||!validTooltip)}>Разрешаю локальное считывание только указанных областей моего игрового окна. {vehicleMode?'Я сам открываю нужную часть карточки автомобиля; его личность и рыночная стоимость не подтверждены.':quoteMode==='unit_table'?'Это цена за одну единицу, а не сумма покупки или баланс.':'Цена относится к одному объявлению, не к балансу или сумме покупок.'}</label>
    </fieldset>
    <div class="actions">
      <button class="primary" disabled={!confirmed||!calibrated||(!validRegions||!validTooltip)||busy||monitorStatus.running} onclick={()=>action(true)}>Начать наблюдение</button>
      <button disabled={!monitorStatus.running||busy} onclick={()=>action(false)}>Остановить</button>
    </div>
    {#if monitorStatus.hotkeys_supported}
      <div class="step"><span>4</span><div><h3>Горячие клавиши (по желанию)</h3><p class="muted">Ctrl + Shift + F9 — начать только в выбранном игровом окне. Ctrl + Shift + F10 — остановить. VEXORA не нажимает клавиши за вас и не переключает окна. Сочетания действуют до отключения или закрытия приложения.</p>
        {#if monitorStatus.hotkeys_enabled}<button onclick={()=>shortcuts(false)} disabled={busy}>Отключить горячие клавиши</button>
        {:else}<button onclick={()=>shortcuts(true)} disabled={!confirmed||!calibrated||(!validRegions||!validTooltip)||busy||monitorStatus.running}>Включить горячие клавиши</button>{/if}
      </div></div>
    {/if}
    {#if !monitorStatus.running&&!calibrated}<p class="muted">Чтобы начать, сначала настройте и подтвердите обе области.</p>{/if}
    <p class="muted">После запуска переключитесь в игру в течение минуты. При потере окна или заголовка наблюдение останавливается; повторный запуск только вручную.</p>
    {#if monitorStatus.recognized_quotes?.length}
      <div class="region">
        <h3>Последние считанные цены</h3>
        {#each monitorStatus.recognized_quotes as quote}<p>{quote.name}{quote.variant?' · '+quote.variant:''} · <b>${Number(quote.price).toLocaleString('ru-RU')}{quote.quote_basis==='visible_unit_ask'?' / шт.':''}</b> · OCR {Math.round(quote.ocr_confidence)}%</p>{/each}
        <small>Два согласованных снимка экрана, не подтверждённая продажа. Доступность и размер лота не проверены; сведения могут устареть. Сигналы о выгоде требуют достаточной истории продаж.</small>
      </div>
    {/if}
    {#if monitorStatus.tooltip_evidence}
      <div class="notice" role="status"><b>Последняя считанная подсказка (OCR)</b><p>{monitorStatus.tooltip_evidence.displayed_date} · средняя цена ${Number(monitorStatus.tooltip_evidence.average_price).toLocaleString('ru-RU')} · продано {monitorStatus.tooltip_evidence.sales_count} · уверенность {Math.round(monitorStatus.tooltip_evidence.ocr_confidence)}%</p><small>Не медиана, не индивидуальные продажи. Привязка к товару не подтверждена. Может быть уже скрыта или относиться к предыдущему экрану. Не влияет на уведомления; не сохраняется на диске.</small></div>
    {/if}
    {#if monitorStatus.vehicle_evidence}<VehicleEvidence evidence={monitorStatus.vehicle_evidence}/>{/if}
    {#if vehicleMode&&monitorStatus.running&&!monitorStatus.vehicle_evidence}<p class="muted" role="status">Ожидаем два согласованных снимка выбранной части автомобиля. Если поля не видны или не уверены, они останутся неизвестными.</p>{/if}
    {#if monitorStatus.local_alerts_available===false&&!vehicleMode}<p role="status">Системные уведомления недоступны. Сигналы остаются в центре уведомлений VEXORA.</p>{/if}
    {#if monitorStatus.reason}<p role="status">{monitorStatus.reason}{#if monitorStatus.count} · Согласованных OCR-наблюдений (не проверены вручную): {monitorStatus.count}{/if}</p>{/if}
  {/if}
  {#if error}<p role="alert" class="notice">{error}</p>{/if}
</section>
<style>
  .screen-card{padding:24px;border:1px solid var(--line,#ffffff1a);border-radius:22px;background:var(--surface,#141725);max-width:1000px;margin:auto}
  .screen-head,.actions{display:flex;gap:12px;align-items:center;flex-wrap:wrap;justify-content:space-between}.actions{justify-content:flex-start;margin-top:16px}
  h2{margin:6px 0 12px}.eyebrow{font-size:11px;letter-spacing:.1em;opacity:.8}.badge{border:1px solid #ffffff30;border-radius:999px;padding:8px 12px}.badge.active{color:#81edba;border-color:#81edba}
  .notice{padding:12px;border:1px solid #e6ba6d70;border-radius:12px;color:#f3d59c;margin:12px 0}.muted{opacity:.75}
  fieldset{border:0;padding:0;min-width:0}.config,.regions{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px}.regions{margin-top:16px}.region{border:1px solid #ffffff20;border-radius:14px;padding:14px}.dimensions{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px}
  label{display:grid;gap:6px;font-size:13px}input,select{width:100%;min-width:0}.check{display:flex;align-items:flex-start;margin-top:16px;gap:10px}.check input{width:auto;margin-top:4px}
  .step{display:grid;grid-template-columns:30px minmax(0,1fr);gap:12px;margin:16px 0}
  .step>span{border:1px solid var(--line);border-radius:50%;color:var(--accent);display:grid;place-items:center;width:30px;height:30px}
  .step h3{margin:0 0 6px;font-size:15px}.step label{margin-top:10px}
  .calibration,.timing{padding:14px;border:1px solid var(--line);border-radius:14px}
  .calibration summary,.timing summary{cursor:pointer;font-weight:650}.calibration p,.timing{margin-top:10px}
  .guide{border:1px solid var(--line);border-radius:12px;padding:10px;display:grid;gap:9px;margin-top:12px}
  .guide-title,.guide-row{border:1px dashed var(--accent);background:#67d7fa12;padding:10px;text-align:center;border-radius:6px}
  .guide-row{min-height:64px;display:grid;place-items:center}.guide small{color:var(--muted)}
  button{padding:12px 18px;border:1px solid #ffffff25;border-radius:12px;background:#ffffff0a;color:inherit}.primary{background:#137c69;color:#fff}button:disabled{opacity:.45}
</style>
