import assert from 'node:assert/strict'
import test from 'node:test'
import { authenticatedEvents } from '../src/events.js'

test('signed events use headers and preserve split UTF-8 and multiline records', async t => {
  const bytes = new TextEncoder().encode('event: receipt\r\ndata: saved 🌱\r\ndata: confirmed\r\n\r\nevent: receipt\ndata: late\n\n')
  let options
  let target
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    options = init
    target = url
    return new Response(new ReadableStream({
      start(controller) {
        for (const value of bytes) controller.enqueue(Uint8Array.of(value))
        controller.close()
      },
    }), {headers: {'content-type': 'text/event-stream; charset=utf-8'}})
  })
  const events = authenticatedEvents('/api/events/stream', () => ({'X-Session-Token': 'private', 'X-Workspace-Id': 'team'}))
  t.after(() => events.close())
  const received = []
  await new Promise(resolve => {
    events.addEventListener('receipt', event => {
      received.push(event.data)
      events.close()
      resolve()
    })
  })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(target, '/api/events/stream')
  assert.deepEqual(options.headers, {'X-Session-Token': 'private', 'X-Workspace-Id': 'team', Accept: 'text/event-stream'})
  assert.ok(options.signal.aborted)
  assert.deepEqual(received, ['saved 🌱\nconfirmed'])
})

test('a revoked stream reports the failure and terminates without scheduling a retry', async t => {
  let retries = 0
  t.mock.method(globalThis, 'fetch', async () => new Response('', {status: 403}))
  t.mock.method(globalThis, 'setTimeout', () => { retries++ })
  const events = authenticatedEvents('/api/events/stream', () => ({}))
  await new Promise(resolve => { events.onerror = resolve })
  await new Promise(resolve => setImmediate(resolve))
  events.close()
  assert.equal(retries, 0)
})
