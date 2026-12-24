let token = ''
export class ApiError extends Error {
  constructor(message, status) { super(message); this.name = 'ApiError'; this.status = status }
}
export function setToken(value) { token = value.trim() }
export async function request(path, method = 'GET', body) {
  const headers = { Accept: 'application/json' }
  if (token) headers.Authorization = 'Bearer ' + token
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api' + path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store', credentials: 'same-origin', signal: AbortSignal.timeout(16000),
  })
  if (!response.ok) {
    const issue = await response.json().catch(() => ({}))
    const detail = issue.detail
    const desc = Array.isArray(detail) ? detail.map((e) => e.loc?.slice(1).join('.') + ': ' + e.msg).join('; ') : typeof detail === 'string' ? detail : ''
    throw new ApiError(desc || ('Ошибка сервиса · ' + response.status), response.status)
  }
  return response.status === 204 ? null : response.json()
}
export async function download(path, filename) {
  const headers = token ? { Authorization: 'Bearer ' + token } : {}
  const response = await fetch('/api' + path, { headers, cache: 'no-store', credentials: 'same-origin', signal: AbortSignal.timeout(25000) })
  if (!response.ok) throw new ApiError('Не удалось скачать файл', response.status)
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = filename; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
export function query(values) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) if (value != null && value !== '') params.set(key, String(value))
  const str = params.toString()
  return str ? '?' + str : ''
}
