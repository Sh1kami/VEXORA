import test from 'node:test'
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'

const nextTick = () => new Promise(resolve => setImmediate(resolve))
test('accepts only exact parent window/origin and authenticates using in-memory token', async () => {
  const token = randomBytes(32).toString('base64url')
  const origin = 'http://tauri.localhost'
  const sent = []
  const requests = []
  const parent = { postMessage: (msg, target) => sent.push({msg, target}) }
  let receive
  globalThis.window = {
    parent,
    addEventListener: (event, callback) => { assert.equal(event, 'message'); receive = callback },
    removeEventListener: (event, callback) => { assert.equal(callback, receive); receive = null },
  }
  globalThis.fetch = async (path, options) => {
    if (path === '/__vexora_embed') return Response.json({protocol: 1, parent_origin: origin})
    requests.push({path, token: options.headers.Authorization})
    assert.equal(path, '/api/status')
    return options.headers.Authorization === 'Bearer ' + token
      ? Response.json({mode: 'production'}) : Response.json({detail: 'auth'}, {status: 401})
  }
  const {initializeEmbeddedAuth,subscribeHostFx} = await import('../src/api.js')
  const fx=[]; const unsubscribe=subscribeHostFx(value=>fx.push(value))
  const promise = initializeEmbeddedAuth()
  // Let fake fetch/Response.json settle.
  for (let n = 0; n < 100 && !receive; n++) await nextTick()
  assert.ok(receive)
  assert.deepEqual(sent[0], {msg: {type: 'vexora:ready', protocol: 1}, target: origin})
  const auth = {type: 'vexora:auth', protocol: 1, token}
  await receive({source: {}, origin, data: auth})
  await receive({source: parent, origin: 'http://evil.example', data: auth})
  await receive({source: parent, origin, data: {type: 'vexora:auth', protocol: 1, token: 'weak'}})
  await receive({source:parent,origin,data:{type:'vexora:host-appearance',protocol:1,visual_fx:false}})
  assert.deepEqual(fx,[null])
  assert.equal(requests.length, 0)
  await receive({source: parent, origin, data: {...auth, token: randomBytes(32).toString('base64url')}})
  assert.equal(sent.some(row => row.msg.type === 'vexora:authenticated'), false)
  await receive({source: parent, origin, data: auth})
  assert.equal(await promise, true)
  assert.ok(receive) // authenticated host appearance listener replaces auth
  const off={type:'vexora:host-appearance',protocol:1,visual_fx:false}
  await receive({source:{},origin,data:off})
  await receive({source:parent,origin:'http://evil.example',data:off})
  await receive({source:parent,origin,data:{...off,visual_fx:'false'}})
  await receive({source:parent,origin,data:{...off,token:'nope'}})
  assert.deepEqual(fx,[null])
  await receive({source:parent,origin,data:off})
  await receive({source:parent,origin,data:{...off,visual_fx:true}})
  assert.deepEqual(fx,[null,false,true])
  unsubscribe()
  assert.equal(requests.length, 2)
  assert.deepEqual(sent.at(-1), {msg: {type: 'vexora:authenticated', protocol:1}, target: origin})
  assert.equal(JSON.stringify(sent).includes(token), false)
  assert.equal(requests.at(-1).token, 'Bearer ' + token)
})
