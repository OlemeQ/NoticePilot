import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { PassThrough } from 'node:stream'
import { setImmediate as waitForImmediate } from 'node:timers/promises'
import { test } from 'node:test'
import {
  PythonReferenceFeedGateway,
  ReferenceFeedGatewayError,
} from '../services/referenceFeedGateway.js'

class ControlledInput extends EventEmitter {
  constructor({ backpressureWrites = 0 } = {}) {
    super()
    this.backpressureWrites = backpressureWrites
    this.writes = []
  }

  write(payload, callback) {
    this.writes.push(JSON.parse(payload))
    queueMicrotask(() => callback?.(null))
    return this.writes.length > this.backpressureWrites
  }

  releaseBackpressure() {
    this.emit('drain')
  }
}

class ControlledChild extends EventEmitter {
  constructor({ exitEvent = 'exit', ...inputOptions } = {}) {
    super()
    this.stdin = new ControlledInput(inputOptions)
    this.stdout = new PassThrough()
    this.stderr = new PassThrough()
    this.exitEvent = exitEvent
    this.killed = false
    this.exitCode = null
    this.keepAlive = setInterval(() => {}, 60_000)
  }

  respond(id, result) {
    this.stdout.write(`${JSON.stringify({ id, ok: true, result })}\n`)
  }

  kill() {
    if (this.killed) return true
    this.killed = true
    clearInterval(this.keepAlive)
    queueMicrotask(() => {
      this.exitCode = 0
      this.emit(this.exitEvent, 0, null)
    })
    return true
  }
}

function controlledGateway(options = {}) {
  const children = []
  const gateway = new PythonReferenceFeedGateway({
    requestTimeoutMs: 250,
    maxQueuedRequests: 2,
    queueWaitTimeoutMs: 250,
    spawnProcess() {
      const child = new ControlledChild(options)
      children.push(child)
      return child
    },
  })
  return { children, gateway }
}

test('RF-GW-RESOURCE-01 rejects work beyond one active and two queued requests', async (t) => {
  const { children, gateway } = controlledGateway()
  t.after(() => gateway.close())

  const first = gateway._request('first', {})
  const second = gateway._request('second', {})
  const third = gateway._request('third', {})
  first.catch(() => {})
  second.catch(() => {})
  third.catch(() => {})

  await assert.rejects(
    gateway._request('fourth', {}),
    (error) =>
      error instanceof ReferenceFeedGatewayError && error.code === 'overloaded',
  )
  assert.equal(children.length, 1)
  assert.equal(children[0].stdin.writes.length, 1)

  children[0].respond('reference-feed-1', { order: 1 })
  assert.deepEqual(await first, { order: 1 })
  await waitForImmediate()
  assert.equal(children[0].stdin.writes.length, 2)
  children[0].respond('reference-feed-2', { order: 2 })
  assert.deepEqual(await second, { order: 2 })
  await waitForImmediate()
  children[0].respond('reference-feed-3', { order: 3 })
  assert.deepEqual(await third, { order: 3 })
})

test('RF-GW-RESOURCE-02 one execution timeout restarts only its worker and preserves queued work', async (t) => {
  const children = []
  const gateway = new PythonReferenceFeedGateway({
    requestTimeoutMs: 25,
    maxQueuedRequests: 1,
    queueWaitTimeoutMs: 250,
    spawnProcess() {
      const child = new ControlledChild()
      children.push(child)
      if (children.length === 2) {
        child.stdin.on('write-complete', () => {})
        const originalWrite = child.stdin.write.bind(child.stdin)
        child.stdin.write = (payload, callback) => {
          const accepted = originalWrite(payload, callback)
          const { id } = JSON.parse(payload)
          queueMicrotask(() => child.respond(id, { recovered: true }))
          return accepted
        }
      }
      return child
    },
  })
  t.after(() => gateway.close())

  const timedOut = gateway._request('slow', {})
  const queued = gateway._request('healthy', {})
  timedOut.catch(() => {})

  await assert.rejects(
    timedOut,
    (error) =>
      error instanceof ReferenceFeedGatewayError && error.code === 'timeout',
  )
  assert.deepEqual(await queued, { recovered: true })
  assert.equal(children.length, 2)
})

test('RF-GW-RESOURCE-03 stdin backpressure blocks the next dispatch until drain', async (t) => {
  const { children, gateway } = controlledGateway({ backpressureWrites: 1 })
  t.after(() => gateway.close())

  const first = gateway._request('first', {})
  const second = gateway._request('second', {})
  second.catch(() => {})
  assert.equal(children[0].stdin.writes.length, 1)

  children[0].respond('reference-feed-1', { order: 1 })
  assert.deepEqual(await first, { order: 1 })
  await waitForImmediate()
  assert.equal(children[0].stdin.writes.length, 1)

  children[0].stdin.releaseBackpressure()
  await waitForImmediate()
  assert.equal(children[0].stdin.writes.length, 2)
  children[0].respond('reference-feed-2', { order: 2 })
  assert.deepEqual(await second, { order: 2 })
})

test('RF-GW-RESOURCE-04 a worker close without exit still releases queued work', async (t) => {
  const children = []
  const gateway = new PythonReferenceFeedGateway({
    requestTimeoutMs: 25,
    maxQueuedRequests: 1,
    queueWaitTimeoutMs: 250,
    spawnProcess() {
      const child = new ControlledChild({
        exitEvent: children.length === 0 ? 'close' : 'exit',
      })
      children.push(child)
      if (children.length === 2) {
        const originalWrite = child.stdin.write.bind(child.stdin)
        child.stdin.write = (payload, callback) => {
          const accepted = originalWrite(payload, callback)
          const { id } = JSON.parse(payload)
          queueMicrotask(() => child.respond(id, { recovered: true }))
          return accepted
        }
      }
      return child
    },
  })
  t.after(() => gateway.close())

  const timedOut = gateway._request('slow', {})
  const queued = gateway._request('healthy', {})
  timedOut.catch(() => {})
  queued.catch(() => {})

  await assert.rejects(timedOut, ReferenceFeedGatewayError)
  assert.deepEqual(await queued, { recovered: true })
  assert.equal(children.length, 2)
})

test('RF-GW-RESOURCE-05 queued work fails closed after the queue-wait deadline', async (t) => {
  const children = []
  const gateway = new PythonReferenceFeedGateway({
    requestTimeoutMs: 250,
    maxQueuedRequests: 1,
    queueWaitTimeoutMs: 20,
    spawnProcess() {
      const child = new ControlledChild()
      children.push(child)
      return child
    },
  })
  t.after(() => gateway.close())

  const active = gateway._request('slow', {})
  active.catch(() => {})

  await assert.rejects(
    gateway._request('queued', {}),
    (error) =>
      error instanceof ReferenceFeedGatewayError && error.code === 'overloaded',
  )
  assert.equal(children.length, 1)
  assert.equal(children[0].stdin.writes.length, 1)
})
