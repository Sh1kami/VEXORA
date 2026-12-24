<script>
  import Icon from './Icon.svelte'
  import { request } from './api.js'
  import { money, percent } from './format.js'
  let { status=null, local=true, demo=false, connection='loading', server='Phoenix', watchlist=[], strategies=[], onState, onWatchlist, onMonitor }=$props()
  let token=$state(''), command=$state(''), operation=$state(''), error=$state(''), note=$state(''), confirmDisconnect=$state(false)
  const busy=$derived(!!operation), ready=$derived(local&&!demo&&connection==='ready'&&status?.available===true)
  const active=$derived(watchlist.filter(row=>row.enabled===true||row.enabled===1))
  const connectionText=$derived(status?.external?'Внешний сервис':status?.enabled?'Уведомления включены':status?.configured?'Чат привязан · пауза':status?.pairing_pending?'Ожидает привязки':status?.available?'Не подключён':'Недоступно')
  const deliveryLabels={sent:'Доставлено',send_unconfirmed:'Отправка не подтверждена · без автоповтора',telegram_unavailable:'Нет связи с Telegram',telegram_rate_limited:'Временное ограничение Telegram',unauthorized:'Токен отклонён',telegram_rejected:'Telegram отклонил отправку',invalid_response:'Недопустимый ответ',storage_unavailable:'Ошибка защищённого хранилища'}
  function unpack(data){
    if(!data||typeof data!=='object')throw new Error('Нет подтверждения от ядра.')
    const {code,command:nextCommand,...safe}=data
    if(typeof nextCommand==='string'&&/^\/start [A-Za-z0-9_-]{10,80}$/.test(nextCommand))command=nextCommand
    if(!safe.pairing_pending)command=''
    onState?.(safe)
    return safe
  }
  async function run(kind,action,success){
    if(busy||!ready)return
    operation=kind;error='';note='';confirmDisconnect=false
    try{const result=unpack(await action());note=typeof success==='function'?success(result):success||''}
    catch(err){error=err?.message||'Не удалось выполнить действие.'}
    finally{operation=''}
  }
  function probe(e){
    e?.preventDefault()
    if(!ready||busy)return
    const secret=token.trim();token=''
    if(!/^\d{1,16}:[A-Za-z0-9_-]{20,128}$/.test(secret)){error='Вставьте токен, который выдал BotFather.';return}
    void run('probe',()=>request('/telegram/probe','POST',{token:secret},30000),'Бот проверен. Теперь подтвердите личный чат.')
  }
  function pair(){void run('pair',()=>request('/telegram/pair','POST',{},20000),r=>r.configured?'Личный чат привязан. Включите уведомления, когда будете готовы.':'Код пока не получен. Отправьте точную команду своему боту и повторите проверку.')}
  function toggle(value){void run('settings',()=>request('/telegram','PATCH',{enabled:value}),value?'Новые подходящие события будут отправляться в личный чат.':'Уведомления приостановлены. Привязка сохранена.')}
  function screenToggle(value){void run('settings',()=>request('/telegram','PATCH',{screen_alerts:value}),value?'Разрешены отдельные уведомления о пассивных наблюдениях экрана.':'Уведомления о пассивных наблюдениях выключены.')}
  function test(){void run('test',()=>request('/telegram/test','POST',{},20000),'Тестовое сообщение отправлено в привязанный личный чат.')}
  function disconnect(){void run('disconnect',()=>request('/telegram','DELETE'), 'Локальная привязка удалена. При необходимости отзовите токен в BotFather.')}
  async function copy(){try{await navigator.clipboard.writeText(command);note='Команда скопирована.'}catch{note='Выделите команду и скопируйте вручную.'}}
  function rules(w){const s=strategies.find(x=>x.id===w.strategy_id);return {target:w.target_price??s?.rules?.target_price,discount:w.min_discount_pct??s?.rules?.min_discount_pct,profit:w.min_profit??s?.rules?.min_net_profit??s?.rules?.min_profit, name:s?.name}}
  const visibleRules=$derived(active.slice(0,6).map(w=>({w,r:rules(w)})))
  const unavailableText=$derived(!local?'Настройка доступна только в локальной VEXORA, а не через удалённый сервер.':demo?'В демо-режиме отправка Telegram отключена.':status?.external?'Настроен отдельный фоновый Telegram-сервис. Остановите его и уберите внешнюю конфигурацию перед личной привязкой.':status?.reason==='windows_required'?'Личная привязка доступна в Windows: токен хранится с защитой DPAPI.':status?.reason==='storage_unavailable'?'Защищённое хранилище недоступно. Сохранение токена запрещено, пока оно не заработает.':'Подключитесь к локальному ядру, чтобы настроить личного бота.')
</script>

<div class="telegram-grid">
  <section class="panel content-panel settings-panel telegram-connect" aria-label="Настройка личного бота">
    <div class="panel-head"><div><div class="eyebrow">ЛИЧНЫЙ БОТ</div><h2>Подключение Telegram</h2></div><span class="item-symbol"><Icon name="telegram"/></span></div>
    <div class="settings-fields">
      <div class="telegram-state" aria-live="polite"><span class={"status-dot"+(status?.enabled?" online":"")}></span><b>{connectionText}</b>{#if status?.bot_username}<span>@{status.bot_username}</span>{/if}</div>
      {#if !ready}
        <div class="line-note compact"><Icon name="shield" size={19}/><span>{unavailableText}</span></div>
      {:else if status.configured}
        <div class="detail-list telegram-details"><div><span>Токен</span><b>•••••••• · защищён</b></div><div><span>Получатель</span><b>Проверенный личный чат</b></div><div><span>Последняя отправка</span><b>{deliveryLabels[status.last_delivery]||'Ещё не отправлялось'}</b></div></div>
        <label class="checkbox telegram-switch"><input type="checkbox" aria-label="Включить уведомления Telegram" checked={status.enabled} disabled={busy} onchange={(e)=>toggle(e.currentTarget.checked)}/> Уведомления о проверенных снимках и тексте</label>
        <small class="muted">Только после вашего подтверждения импорта. Новый сигнал должен соответствовать условиям избранного. Старые сигналы при включении не рассылаются.</small>
        <div class="screen-choice"><label class="checkbox"><input type="checkbox" aria-label="Уведомления о пассивных наблюдениях экрана" checked={status.screen_alerts} disabled={busy||(!status.enabled&&!status.screen_alerts)} onchange={(e)=>screenToggle(e.currentTarget.checked)}/> Также уведомлять о пассивных наблюдениях экрана</label><small class="muted">Отдельное разрешение: только при вручную запущенном мониторе и уверенном распознавании. Данные OCR могут ошибаться, а доступность товара не подтверждается.</small>{#if onMonitor}<button class="button tertiary" onclick={onMonitor}><Icon name="radar" size={16}/> Настроить монитор экрана</button>{/if}</div>
        <div class="button-row"><button class="button primary" onclick={test} disabled={busy}><Icon name="telegram" size={17}/>{operation==='test'?'Отправка…':'Отправить тестовое сообщение'}</button><button class="button tertiary danger" onclick={()=>{confirmDisconnect=true;note='';error=''}} disabled={busy}><Icon name="trash" size={17}/> Удалить привязку</button></div>
        {#if confirmDisconnect}<div class="disconnect-box"><p>Удалить токен и привязку этого компьютера? Автоматические уведомления прекратятся. Отзыв токена в самом Telegram выполняется отдельно через @BotFather.</p><div class="button-row"><button class="button secondary danger" onclick={disconnect} disabled={busy}>Удалить локально</button><button class="button tertiary" onclick={()=>confirmDisconnect=false}>Отмена</button></div></div>{/if}
      {:else if status.pairing_pending}
        <div class="telegram-step"><span class="step-marker">2</span><div><b>Подтвердите личный чат</b><p>Откройте @{status.bot_username||'вашего бота'} в Telegram и отправьте ему точную команду. Не отправляйте код в группы или другим людям.</p></div></div>
        {#if command}<div class="pair-command"><code>{command}</code><button class="button secondary" onclick={copy} disabled={busy}>Копировать</button></div>{:else}<p class="muted">Если уже отправили команду, нажмите «Проверить привязку». Если код потерян, отмените и начните заново.</p>{/if}
        {#if status.pairing_expires_at}<small class="muted">Код действует до {new Date(status.pairing_expires_at*1000).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'})}.</small>{/if}
        <div class="button-row"><button class="button primary" onclick={pair} disabled={busy}><Icon name="check" size={17}/>{operation==='pair'?'Проверяем…':'Проверить привязку'}</button><button class="button tertiary" onclick={disconnect} disabled={busy}>Начать заново</button></div>
      {:else}
        <div class="telegram-step"><span class="step-marker">1</span><div><b>Создайте своего бота</b><p>В Telegram найдите официальный <strong>@BotFather</strong>, отправьте <code>/newbot</code>, задайте имя и уникальный username, оканчивающийся на bot. Скопируйте выданный токен.</p></div></div>
        <form class="token-form" onsubmit={probe}>
          <label class="field">Токен BotFather<input type="password" maxlength="200" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="Вставьте токен" bind:value={token} disabled={busy}/><small>Проверяется через официальный Telegram API. В ответах, SQLite и резервных копиях токен не хранится.</small></label>
          <button class="button primary" type="submit" disabled={busy||!token.trim()}><Icon name="check" size={17}/>{operation==='probe'?'Проверяем бота…':'Проверить токен'}</button>
        </form>
      {/if}
      {#if error}<p class="form-error" role="alert">{error}</p>{/if}
      {#if note}<p class="telegram-note" role="status"><Icon name="info" size={17}/>{note}</p>{/if}
      <div class="line-note compact"><Icon name="shield" size={18}/><span>Только личный чат и ваш бот. Токен сохраняется зашифрованным в Windows после привязки. Не передавайте токен или код другим людям.</span></div>
    </div>
  </section>
  <div class="telegram-side">
    <section class="panel content-panel settings-panel">
      <div class="panel-head"><div><div class="eyebrow">ФИЛЬТР СИГНАЛОВ</div><h2>Что будет приходить</h2></div><span class="item-symbol"><Icon name="star"/></span></div>
      <div class="settings-fields">
        <p class="muted">Сервер: <b>{server}</b>. Сигналы используют уже заданные вами условия избранного и стратегии. Недавнее ручное наблюдение (до 30 минут) не является продажей или подтверждением наличия.</p>
        <div class="favorite-count"><span>Отслеживаемых товаров</span><strong>{active.length}</strong></div>
        {#if active.length}<div class="favorite-rules">{#each visibleRules as {w,r} (w.item_id)}<div><b>{w.name||w.item_id}</b><small>{r.name||'Стратегия'} · цель {money(r.target)} · скидка {percent(r.discount)} · прибыль {money(r.profit)}</small></div>{/each}{#if active.length>6}<small class="muted">Ещё {active.length-6} в избранном</small>{/if}</div>{:else}<p class="muted">Пока нет активных товаров. Добавьте избранное и установите пороги, чтобы получать сигналы.</p>{/if}
        <button class="button secondary" onclick={onWatchlist}><Icon name="star" size={17}/> Настроить избранное и пороги</button>
      </div>
    </section>
    <section class="panel content-panel settings-panel">
      <div class="panel-head"><div><div class="eyebrow">ВАЖНО</div><h2>Как это работает</h2></div><span class="item-symbol"><Icon name="info"/></span></div>
      <div class="settings-fields telegram-explainer"><p><b>Только новые события.</b> После сохранения подходящего наблюдения VEXORA может отправить текст с товаром, ценой, сервером и временем; не отправляет снимок, исходный OCR-текст или историю чата.</p><p><b>Локальная работа.</b> Уведомления приходят, пока ядро VEXORA запущено и доступен Telegram. Отправка не повторяется автоматически при неизвестном результате.</p><p><b>Никаких действий в игре.</b> Никаких покупок, продаж или автоматических кликов. Наблюдения не гарантируют наличия товара; проверяйте вручную. Нельзя обещать отсутствие риска по правилам проекта.</p></div>
    </section>
  </div>
</div>
<style>
  .telegram-grid{display:grid;grid-template-columns:minmax(0,1.05fr) minmax(0,.95fr);gap:14px;align-items:start}
  .telegram-grid :global(.content-panel){margin:0}.telegram-side{display:grid;gap:14px;min-width:0}
  .telegram-state{display:flex;align-items:center;gap:9px;flex-wrap:wrap;width:100%;padding:13px;border:1px solid var(--line);border-radius:10px;background:rgba(var(--accent-rgb),.035);font-size:13px}
  .telegram-state>span:last-child:not(.status-dot){margin-left:auto;color:var(--muted);overflow-wrap:anywhere}
  .telegram-step{display:flex;gap:13px;align-items:flex-start;width:100%;padding:4px 0}
  .telegram-step b{display:block;margin-bottom:5px;font-size:14px}.telegram-step p{color:var(--muted);font-size:13px;line-height:1.6}
  .step-marker{width:30px;height:30px;display:grid;place-items:center;flex:none;background:rgba(var(--accent-rgb),.09);border:1px solid var(--line);border-radius:9px;color:var(--accent);font-weight:700}
  .token-form{display:flex;flex-direction:column;gap:12px;align-items:flex-start;width:100%}
  .telegram-details{width:100%}.telegram-switch{font-weight:650}
  .screen-choice{display:grid;gap:8px;width:100%;padding:12px;background:rgba(var(--accent-rgb),.025);border:1px solid var(--line);border-radius:10px}.screen-choice :global(.button){justify-self:start}
  .pair-command{width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:12px;background:rgba(var(--accent-rgb),.045);border:1px solid var(--line);border-radius:10px}
  .pair-command code{font-size:13px;color:var(--accent);overflow-wrap:anywhere;user-select:all;min-width:0}
  .telegram-note{display:flex;align-items:flex-start;gap:7px;color:var(--positive);font-size:12px}.telegram-note :global(svg){flex:none}
  .disconnect-box{width:100%;border:1px solid var(--line);border-radius:10px;padding:10px;display:grid;gap:10px}.disconnect-box p{font-size:12px;color:var(--muted)}
  .favorite-count{display:flex;align-items:center;justify-content:space-between;width:100%;padding:12px;border:1px solid var(--line);border-radius:10px;color:var(--muted);font-size:12px}.favorite-count strong{font-size:22px;color:var(--accent)}
  .favorite-rules{display:grid;gap:8px;width:100%;min-width:0}.favorite-rules>div{padding-bottom:8px;border-bottom:1px solid var(--line);display:grid;gap:3px}.favorite-rules b,.favorite-rules small{overflow-wrap:anywhere}.favorite-rules small{color:var(--muted)}
  .telegram-explainer p{color:var(--muted);line-height:1.65}.telegram-explainer b{color:var(--text)}
  @media(max-width:890px){.telegram-grid{grid-template-columns:1fr;gap:10px}.telegram-side{gap:10px}}
</style>
