let token = ''
let authenticatedHostFx = null
const hostFxObservers = new Set()
let removeHostAppearance = null

// The host may only suppress local decorative FX. This is volatile,
// never read from query/storage and never sent to the settings API.
export function subscribeHostFx(callback) {
  hostFxObservers.add(callback)
  callback(authenticatedHostFx)
  return ()=>hostFxObservers.delete(callback)
}
function enableHostAppearance(parent,parentOrigin) {
  removeHostAppearance?.()
  authenticatedHostFx=null
  const receive=event=>{
    if(event.source!==parent||event.origin!==parentOrigin)return
    const data=event.data
    if(!data||typeof data!=='object'||Object.keys(data).length!==3||
       data.type!=='vexora:host-appearance'||data.protocol!==1||
       typeof data.visual_fx!=='boolean')return
    authenticatedHostFx=data.visual_fx
    for(const callback of hostFxObservers)callback(authenticatedHostFx)
  }
  window.addEventListener('message',receive)
  removeHostAppearance=()=>window.removeEventListener('message',receive)
}
export class ApiError extends Error {
  constructor(message, status) { super(message); this.name = 'ApiError'; this.status = status }
}
export function setToken(value) { token = value.trim() }
export async function request(path, method = 'GET', body, timeoutMs = 16000) {
  const headers = { Accept: 'application/json' }
  if (token) headers.Authorization = 'Bearer ' + token
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api' + path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store', credentials: 'same-origin', signal: AbortSignal.timeout(timeoutMs),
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

// A child iframe learns the permitted parent origin from its own loopback
// server, never from document.referrer, the URL, or a message payload.
const EMBED_ORIGINS = new Set([
  'http://tauri.localhost', 'https://tauri.localhost',
  'http://localhost:1420', 'http://127.0.0.1:1420',
])
export async function initializeEmbeddedAuth() {
  if (window.parent === window) return false
  const response = await fetch('/__vexora_embed', {
    cache: 'no-store', credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(5000),
  })
  if (!response.ok) throw new Error('Встроенный режим не подтверждён')
  const config = await response.json()
  if (config.protocol !== 1 || !EMBED_ORIGINS.has(config.parent_origin)) {
    throw new Error('Встроенный режим не подтверждён')
  }
  const parent = window.parent
  const parentOrigin = config.parent_origin
  return new Promise((resolve, reject) => {
    let done = false
    let verifying = false
    let retry, deadline
    function cleanup() {
      done = true
      clearInterval(retry)
      clearTimeout(deadline)
      window.removeEventListener('message', receive)
    }
    function ready() {
      if (!done && !verifying) parent.postMessage({ type: 'vexora:ready', protocol: 1 }, parentOrigin)
    }
    async function receive(event) {
      if (done || verifying || event.source !== parent || event.origin !== parentOrigin) return
      const data = event.data
      if (!data || data.type !== 'vexora:auth' || data.protocol !== 1 ||
          typeof data.token !== 'string' || !/^[A-Za-z0-9_-]{43,128}$/.test(data.token)) return
      verifying = true
      setToken(data.token)
      try {
        // A successful authenticated same-origin API response is the final
        // handshake. The credential remains in this module's memory only.
        const status = await request('/status')
        if (done) return
        if (status?.mode !== 'production') throw new Error('Invalid embedded status')
        cleanup()
        // Register only after the authenticated status succeeds, and before
        // notifying the parent so the first trusted appearance message lands.
        enableHostAppearance(parent,parentOrigin)
        parent.postMessage({ type: 'vexora:authenticated', protocol: 1 }, parentOrigin)
        resolve(true)
      } catch {
        if (!done) {
          setToken('')
          verifying = false
          ready()
        }
      }
    }
    window.addEventListener('message', receive)
    retry = setInterval(ready, 500)
    deadline = setTimeout(() => {
      cleanup()
      setToken('')
      reject(new Error('Авторизация модуля VEXORA не завершена'))
    }, 12000)
    ready()
  })
}
