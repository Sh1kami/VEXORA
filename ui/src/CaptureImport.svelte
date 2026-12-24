<script>
  import { onMount } from 'svelte'
  import { request,query } from './api.js'
  import Icon from './Icon.svelte'
  let {server,onSaved}=$props()
  let capability=$state(null),method=$state('text'),text=$state(''),fileName=$state(''),imageData=$state('')
  let preview=$state(null),rows=$state([]),catalog=$state([]),observed=$state(''),confirmed=$state(false),busy=$state(false)
  let error=$state(''),result=$state(null),alive=true
  let chosen=$derived(rows.filter(r=>r.selected).length)
  onMount(()=>{
    (async()=>{
      try {
        const [caps,items]=await Promise.all([request('/ocr/capabilities','GET',undefined,45000),request('/catalog'+query({server,limit:1000}))])
        if(!alive)return
        capability=caps;catalog=items
      }catch(err){if(alive)error=err.message}
    })()
    return()=>{alive=false}
  })
  function resetReview(){preview=null;rows=[];observed='';confirmed=false;result=null;error=''}
  function setMethod(value){method=value;resetReview();if(value==='text'){imageData='';fileName=''}else{text=''}}
  async function chooseImage(e){
    resetReview();imageData='';fileName=''
    const file=e.currentTarget.files?.[0]
    if(!file)return
    if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>(capability?.max_image_bytes??3*1024*1024)){error='PNG, JPEG или WebP до 3 МБ.';return}
    try{
      const url=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(file)})
      if(!alive)return
      imageData=String(url);fileName=file.name
    }catch{error='Не удалось прочитать выбранный снимок.'}
  }
  async function parse(){
    resetReview();busy=true
    try{
      const data=await request('/ocr/preview','POST',method==='text'?{server,text}:{server,image_base64:imageData.split(',')[1]},65000)
      if(!alive)return
      preview=data
      rows=data.candidates.map(r=>({...r,selected:false,item_id:r.matches?.length===1?r.matches[0].item_id:''}))
    }catch(err){if(alive)error=err.message}
    finally{if(alive)busy=false}
  }
  function addRow(){
    if(rows.length>=100)return
    rows=[...rows,{name:'',price:undefined,quantity:1,item_id:'',evidence:'Строка, добавленная вручную',selected:false}]
    confirmed=false
  }
  function currentTime(){
    const now=new Date()
    const local=new Date(now.getTime()-now.getTimezoneOffset()*60000)
    observed=local.toISOString().slice(0,16)
  }
  async function commit(){
    if(!preview||!confirmed||!chosen||busy)return
    error='';busy=true
    try{
      const selected=rows.filter(r=>r.selected)
      const date=new Date(observed)
      if(!observed||!Number.isFinite(date.getTime()))throw new Error('Укажите фактическое время наблюдения.')
      if(selected.some(r=>!r.name.trim()||!Number.isSafeInteger(r.price)||r.price<=0||!Number.isSafeInteger(r.quantity)||r.quantity<=0))throw new Error('Проверьте названия, целые цены и количества.')
      const payload={server:preview.server,mode:preview.mode,capture_hash:preview.capture_hash,preview_proof:preview.preview_proof,observed_at:date.toISOString(),confirmed:true,
                      rows:selected.map(r=>({name:r.name.trim(),item_id:r.item_id.trim()||null,price:r.price,quantity:r.quantity}))}
      const saved=await request('/ocr/commit','POST',payload)
      if(!alive)return
      result=saved;confirmed=false;imageData='';fileName='';text='';rows=[];preview=null
      await onSaved?.(saved)
    }catch(err){if(alive)error=err.message}
    finally{if(alive)busy=false}
  }
</script>

<div class="capture-import">
  <p class="modal-copy"><b>Только ручной снимок или текст.</b> Вы сами выбираете файл. Анализ выполняется на этом компьютере; исходное изображение и распознанный текст не сохраняются после обработки. Нет доступа к игре, автоматического захвата экрана или действий с объявлениями.</p>
  <div class="line-note compact"><Icon name="info" size={17}/> Записываются только проверенные наблюдения цен, не продажи и не доступность объявления в реальном времени. Сервер: <b>{server}</b>. Если включён личный Telegram, новый подходящий сигнал после подтверждения может отправиться в привязанный чат.</div>
  <div class="segmented" aria-label="Способ ручного импорта">
    <button class:chosen={method==='text'} aria-pressed={method==='text'} onclick={()=>setMethod('text')} disabled={busy}>Текст с ценами</button>
    <button class:chosen={method==='image'} aria-pressed={method==='image'} onclick={()=>setMethod('image')} disabled={busy||!capability?.image}>Выбрать снимок</button>
  </div>
  {#if capability?.engine==='bundled-tesseract'}<p class="muted capture-hint">Встроенное локальное OCR · русский и английский. Дополнительная установка не нужна.</p>{:else if capability&&!capability.image}<p class="muted capture-hint">Встроенное или установленное локальное OCR недоступно. Можно переписать или вставить уже распознанный текст; приложение не отправляет изображение в облако.</p>
  {:else if capability?.image&&!capability.languages.includes('rus')}<p class="muted capture-hint">В Tesseract нет русского языка: подписи на снимке могут распознаваться неверно. Проверьте все строки или используйте текст.</p>{/if}
  {#if method==='text'}
    <label class="field">Текст объявления<textarea rows="4" maxlength="40000" placeholder={'Бронежилет — $12 000\nКроссовки | 250 000 $\nКуртка\nЦена: 1 200 000'} bind:value={text} oninput={resetReview} disabled={busy}></textarea><small>Одна строка — название и цена со знаком $ или явной подписью «Цена:». Полные целые суммы; сокращения проверяйте и вводите вручную.</small></label>
  {:else}
    <label class="field">Выбрать сохранённый снимок<input type="file" accept="image/png,image/jpeg,image/webp" onchange={chooseImage} disabled={busy}/></label>
    {#if imageData}<img class="capture-image" src={imageData} alt="Выбранный пользователем снимок"/><small class="muted">{fileName}</small>{/if}
  {/if}
  <button class="button primary" onclick={parse} disabled={busy||(method==='text'?!text.trim():!imageData)}><Icon name="upload" size={17}/>{busy?'Обработка…':method==='text'?'Разобрать текст':'Распознать локально'}</button>
  {#if preview}
    <section class="capture-review" aria-label="Проверка кандидатов">
      <div class="panel-head"><div><span class="eyebrow">ПРОВЕРКА ПЕРЕД СОХРАНЕНИЕМ</span><h2>Кандидаты · {rows.length}</h2></div><button class="button secondary" onclick={addRow} disabled={busy||rows.length>=100}>Добавить строку</button></div>
      {#if preview.duplicate_capture}<p class="notice warning-notice">Такой снимок или текст уже был импортирован для этого сервера. Повторное сохранение не создаст новые наблюдения.</p>{/if}
      <p class="capture-hint muted">Исправьте название и цену за одну единицу, выберите точный ID каталога или оставьте поле пустым для ручного товара. Отметьте каждую проверенную строку. Одинаковые строки снимка не считаются отдельными объявлениями.</p>
      {#if preview.duplicate_lines}<p class="capture-hint muted">Повторяющиеся строки объединены: {preview.duplicate_lines}.</p>{/if}
      {#if preview.unparsed_count}<details class="capture-details"><summary>Не разобрано: {preview.unparsed_count} строк · проверьте вручную</summary><pre>{preview.unparsed.map(r=>r.line+': '+r.text).join('\n')}</pre></details>{/if}
      {#if method==='image'}<details class="capture-details"><summary>Распознанный текст (не сохранён)</summary><pre>{preview.text||'Нет текста'}</pre></details>{/if}
      <datalist id="capture-catalog-ids">{#each catalog as item}<option value={item.item_id} label={item.name+' · '+(item.variant||'Базовый')}></option>{/each}</datalist>
      {#each rows as row,i}
        <div class="capture-row">
          <label class="checkbox"><input type="checkbox" bind:checked={row.selected} onchange={()=>confirmed=false} disabled={busy}/> Строка {i+1} проверена</label>
          <small class="capture-evidence">{row.evidence}</small>
          <label class="field">Название<input maxlength="200" bind:value={row.name} oninput={()=>confirmed=false} disabled={busy}/></label>
          <div class="form-grid"><label class="field">Цена за единицу<input type="number" min="1" max="1000000000000" step="1" bind:value={row.price} oninput={()=>confirmed=false} disabled={busy}/></label><label class="field">Количество<input type="number" min="1" max="100000" step="1" bind:value={row.quantity} oninput={()=>confirmed=false} disabled={busy}/></label></div>
          <label class="field">ID существующего товара (необязательно)<input maxlength="128" list="capture-catalog-ids" bind:value={row.item_id} oninput={()=>confirmed=false} disabled={busy}/><small>Пусто: точное совпадение названия или новый ручной товар. При нескольких вариантах выберите ID.</small></label>
          {#if row.matches?.length>1}<small class="muted">Совпадения: {row.matches.map(m=>m.item_id+' · '+(m.variant||'Базовый')).join(', ')}</small>{/if}
        </div>
      {/each}
      <label class="field">Фактическое время наблюдения (местное)<input type="datetime-local" bind:value={observed} onchange={()=>confirmed=false} disabled={busy}/></label>
      <button class="button tertiary" onclick={()=>{currentTime();confirmed=false}} disabled={busy}>Указать текущее время</button>
      <label class="checkbox"><input type="checkbox" bind:checked={confirmed} disabled={busy||!chosen||!observed}/> Я сверил выбранные строки, цены, количества и время. Записать как ручные наблюдения.</label>
      <button class="button primary" onclick={commit} disabled={busy||!confirmed||!chosen||!observed||preview.duplicate_capture}><Icon name="check" size={17}/> Подтвердить {chosen} наблюдений</button>
    </section>
  {/if}
  {#if error}<p class="form-error" role="alert">{error}</p>{/if}
  {#if result}<div class="notice" role="status"><Icon name="check" size={17}/><p>{result.duplicate_capture?'Снимок уже был импортирован.':`Сохранено наблюдений: ${result.accepted}; новых ручных товаров: ${result.created_catalog}; повторов: ${result.duplicate}.`}</p></div>{/if}
</div>
