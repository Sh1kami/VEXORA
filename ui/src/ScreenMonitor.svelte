<script>
  import {request} from './api.js'
  let {server='',demo=false,local=false,connection=''}=$props()
  let monitorStatus=$state({state:'off',running:false,supported:false})
  let title=$state('Grand Theft Auto V'), marker=$state('Маркетплейс'), interval=$state(5), confirmed=$state(false)
  let header=$state({x:0,y:0,width:400,height:60})
  let rows=$state({x:0,y:100,width:800,height:500})
  let error=$state(''), busy=$state(false), ready=false
  const titles=['Grand Theft Auto V','Grand Theft Auto V Legacy','Grand Theft Auto V Enhanced','RAGE Multiplayer','RAGE MP','Majestic RP']
  const markers=['Маркетплейс','Торговая площадка','Marketplace']
  const labels={off:'Выключено',waiting:'Ожидание окна',running:'Наблюдение',paused:'Приостановлено'}
  const dims=[['x','X'],['y','Y'],['width','Ширина'],['height','Высота']]
  async function refresh(){
    try {
      monitorStatus=await request('/screen-monitor/status')
      if(!ready && monitorStatus.config){
        ({title,marker,interval,header,rows}=monitorStatus.config)
        confirmed=false
      }
      ready=true
    } catch(e){if(!ready)error=e.message}
  }
  $effect(()=>{if(local&&!demo&&connection==='ready'){void refresh();const timer=setInterval(refresh,1500);return()=>clearInterval(timer)}})
  async function action(start){
    busy=true;error=''
    try{
      monitorStatus=await request('/screen-monitor/'+(start?'start':'stop'),'POST',start?{server,title,marker,interval,header,rows,confirmed}:undefined,25000)
    }catch(e){error=e.message}finally{busy=false}
  }
</script>
<section class="screen-card">
  <div class="screen-head"><div><span class="eyebrow">ЛОКАЛЬНО • ТОЛЬКО ЧТЕНИЕ</span><h2>Наблюдение за маркетплейсом</h2></div><span class={"badge"+(monitorStatus.running?" active":"")}>{labels[monitorStatus.state]||'Выключено'}</span></div>
  <p>Распознаёт только видимые цены в выбранной области окна. Не управляет игрой, не покупает и не продаёт. Изображения не сохраняются и не отправляются.</p>
  <div class="notice">Риск санкций со стороны игры не исключён. Наблюдения OCR не подтверждают наличие товара. Проверьте цену самостоятельно.</div>
  {#if demo||!local||!monitorStatus.supported}
    <p>Функция доступна только в локальном приложении Windows вне демо-режима.</p>
  {:else}
    <p class="muted">Координаты задаются относительно клиентской области окна игры в пикселях. Укажите отдельно заголовок и только строки с названием и полной ценой одного объявления.</p>
    <fieldset disabled={monitorStatus.running||busy}>
      <div class="config"><label>Заголовок окна<select bind:value={title}>{#each titles as item}<option value={item}>{item}</option>{/each}</select></label><label>Текст заголовка<select bind:value={marker}>{#each markers as item}<option value={item}>{item}</option>{/each}</select></label><label>Интервал (сек.)<input type="number" min="3" max="30" step="1" bind:value={interval}></label></div>
      <div class="regions">
        {#each [{name:'Заголовок',region:header},{name:'Названия и цены',region:rows}] as area}
          <div class="region"><strong>{area.name}</strong><div class="dimensions">{#each dims as [key,label]}<label>{label}<input type="number" min={key==='width'?32:key==='height'?20:0} step="1" bind:value={area.region[key]}></label>{/each}</div></div>
        {/each}
      </div>
      <label class="check"><input type="checkbox" bind:checked={confirmed}>Я проверил области: видна только торговая площадка, цена относится к одному объявлению, не к балансу или сумме покупок.</label>
    </fieldset>
    <div class="actions">
      <button class="primary" disabled={!confirmed||busy||monitorStatus.running} onclick={()=>action(true)}>Начать наблюдение</button>
      <button disabled={!monitorStatus.running||busy} onclick={()=>action(false)}>Остановить</button>
    </div>
    <p class="muted">После запуска переключитесь в игру в течение минуты. При потере окна или заголовка наблюдение останавливается; автоматического возобновления нет — запустить повторно можно только вручную.</p>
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
  button{padding:12px 18px;border:1px solid #ffffff25;border-radius:12px;background:#ffffff0a;color:inherit}.primary{background:#137c69;color:#fff}button:disabled{opacity:.45}
</style>
