const nf = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 })
const ni = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 })
const dt = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
export const numeric = (v) => v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v))
export const money = (v) => numeric(v) ? (Number(v) < 0 ? '−' : '') + '$' + ni.format(Math.abs(Number(v))) : '—'
export const number = (v) => numeric(v) ? nf.format(Number(v)) : '—'
export const percent = (v) => numeric(v) ? nf.format(Number(v)) + '%' : '—'
export const time = (v) => v && Number.isFinite(new Date(v).valueOf()) ? dt.format(new Date(v)) : '—'
export const safeImage = (v) => {
  try { const url = new URL(v); return url.protocol === 'https:' ? url.href : null } catch { return null }
}
export const label = (kind) => ({
  new_below_market: 'Ниже рынка', below_market: 'Ниже рынка', price_drop: 'Снижение цены',
  anomalous_price: 'Аномальная цена', anomalously_low: 'Аномальная цена', anomaly: 'Аномальная цена',
  target_price: 'Целевая цена', target_reached: 'Целевая цена', market_shift: 'Рынок изменился',
  rare_item: 'Редкое предложение', personal_target: 'Целевая цена', new_listing: 'Новое объявление',
  conservative: 'Консервативный', realistic: 'Реалистичный', optimistic: 'Оптимистичный',
  buy: 'Покупка', sell: 'Продажа', reset: 'Сброс', purchase: 'Покупка', sale: 'Продажа',
  manual: 'Ручной импорт', unconfigured: 'Не подключён', unavailable: 'Не подключён', waiting: 'Ожидание',
  connected: 'Подключён', available: 'Доступен', disabled: 'Отключён', demo: 'Демо-режим',
  active: 'Активно', ignored: 'Скрыто', 'manual_import': 'Ручной импорт', 'not_configured': 'Не подключён',
}[kind] ?? String(kind ?? '—'))
