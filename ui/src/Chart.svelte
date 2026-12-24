<script>
  import { money, time, numeric } from './format.js'
  import Icon from './Icon.svelte'
  let { rows = [], comparison = [], name = '', otherName = '', grouped = false, observed = false } = $props()
  let selected = $state(null)
  const WIDTH = 820, HEIGHT = 260, L = 86, R = 20, T = 20, B = 42
  const points = (values) => values
    .map((row) => ({ price: row.price ?? row.median ?? row.value ?? row.avg_price ?? row.average_price ?? row.mean, date: row.sold_at ?? row.observed_at ?? row.date ?? row.day ?? row.period_start }))
    .filter((row) => numeric(row.price) && row.date && Number.isFinite(Date.parse(row.date)))
    .sort((a, b) => Date.parse(a.date) - Date.parse(b.date))
  const own = $derived(points(rows))
  const other = $derived(points(comparison))
  const all = $derived([...own, ...other])
  const minPrice = $derived(all.length ? Math.min(...all.map((x) => Number(x.price))) : 0)
  const maxPrice = $derived(all.length ? Math.max(...all.map((x) => Number(x.price))) : 0)
  const padding = $derived(Math.max(1, (maxPrice - minPrice) * 0.1, maxPrice * 0.035))
  const lo = $derived(Math.max(0, minPrice - padding))
  const hi = $derived(maxPrice + padding)
  const from = $derived(all.length ? Math.min(...all.map((x) => Date.parse(x.date))) : 0)
  const until = $derived(all.length ? Math.max(...all.map((x) => Date.parse(x.date))) : from)
  const x = (d) => from === until ? (WIDTH + L - R) / 2 : L + ((Date.parse(d) - from) / (until - from)) * (WIDTH - L - R)
  const y = (v) => T + (1 - (Number(v) - lo) / (hi - lo)) * (HEIGHT - T - B)
  const line = (p) => p.map((v, i) => (i === 0 ? 'M' : 'L') + x(v.date) + ',' + y(v.price)).join(' ')
  const grid = $derived([0, 1, 2, 3, 4].map((i) => lo + ((hi - lo) * i) / 4))
  const area = $derived(own.length > 1 ? line(own) + ' L' + x(own.at(-1).date) + ',' + (HEIGHT - B) + ' L' + x(own[0].date) + ',' + (HEIGHT - B) + ' Z' : '')
  function focusPoint(row, series) { selected = { row, series } }
  $effect(() => { if (rows || comparison) selected = null })
</script>
{#if own.length || other.length}
  <div class="chart">
    <div class="chart-legend">
      {#if own.length}<span><i></i>{name || 'Основной товар'}</span>{/if}
      {#if other.length}<span><i class="alt"></i>{otherName || 'Сравнение'}</span>{/if}
      {#if grouped}<span class="muted">Дневные агрегаты</span>{/if}{#if observed}<span class="muted">Отдельные наблюдения, не продажи</span>{/if}
    </div>
    <svg viewBox={'0 0 ' + WIDTH + ' ' + HEIGHT} role="img" aria-label={observed ? 'График наблюдений объявлений' : grouped ? 'График дневных агрегатов' : 'График подтверждённых продаж'}>
      <defs><linearGradient id="chart-fill" x1="0" x2="0" y1="0" y2="1" gradientUnits="objectBoundingBox"><stop stop-color="var(--accent)" stop-opacity=".24"/><stop offset="1" stop-color="var(--accent)" stop-opacity="0"/></linearGradient></defs>
      {#each grid as v}
        <line x1={L} x2={WIDTH-R} y1={y(v)} y2={y(v)} stroke="var(--line)"/>
        <text x={L-12} y={y(v)+4} text-anchor="end">{money(v)}</text>
      {/each}
      {#if from !== until}
        {#each [0, .25, .5, .75, 1] as mark}
          {@const d = new Date(from + (until - from)*mark)}
          <text x={x(d)} y={HEIGHT-12} text-anchor={mark === 0 ? 'start' : mark === 1 ? 'end' : 'middle'}>{d.toLocaleDateString('ru-RU', {day:'numeric',month:'short'})}</text>
        {/each}
      {:else}
        <text x={(WIDTH+L-R)/2} y={HEIGHT-12} text-anchor="middle">{new Date(from).toLocaleDateString('ru-RU',{day:'numeric',month:'short'})}</text>
      {/if}
      {#if area && !observed}<path d={area} fill="url(#chart-fill)" />{/if}
      {#if own.length > 1 && !observed}<path d={line(own)} stroke="var(--accent)" stroke-width="2.3" vector-effect="non-scaling-stroke" fill="none" stroke-linejoin="round" />{/if}
      {#if other.length > 1 && !observed}<path d={line(other)} stroke="var(--chart-alt)" stroke-width="2.2" stroke-dasharray="5 5" vector-effect="non-scaling-stroke" fill="none" />{/if}
      {#each own as row, i}
        <circle cx={x(row.date)} cy={y(row.price)} r={selected?.row === row || own.length <= 2 ? 5 : 3} fill="var(--accent)" role="button" tabindex={own.length < 40 ? 0 : -1} aria-label={money(row.price) + ', ' + time(row.date)} onfocus={() => focusPoint(row, name)} onpointerenter={() => focusPoint(row, name)} onclick={() => focusPoint(row, name)} onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') focusPoint(row, name) }}/>
      {/each}
      {#each other as row}
        <circle cx={x(row.date)} cy={y(row.price)} r={selected?.row === row || other.length <= 2 ? 5 : 3} fill="var(--chart-alt)" role="button" tabindex={other.length < 40 ? 0 : -1} aria-label={(otherName || 'Сравнение') + ': ' + money(row.price) + ', ' + time(row.date)} onfocus={() => focusPoint(row, otherName)} onpointerenter={() => focusPoint(row, otherName)} onclick={() => focusPoint(row, otherName)} onkeydown={(e) => { if (e.key === 'Enter' || e.key === ' ') focusPoint(row, otherName) }}/>
      {/each}
    </svg>
    <p class="chart-detail" aria-live="polite">{selected ? (selected.series ? selected.series + ' · ' : '') + money(selected.row.price) + ' · ' + time(selected.row.date) : 'Наведите курсор или выберите точку графика.'}</p>
  </div>
{:else}
  <div class="empty chart-empty"><div class="empty-icon"><Icon name="analytics" size={25}/></div><h3>Нет точек за выбранный период</h3><p>{observed?'Импортируйте наблюдения объявлений или выберите другой период.':'Импортируйте продажи или выберите другой период.'}</p></div>
{/if}
