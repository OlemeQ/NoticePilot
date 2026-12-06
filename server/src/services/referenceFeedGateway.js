import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { createInterface } from 'node:readline'

const DEFAULT_BRIDGE_PATH = fileURLToPath(
  new URL('../../python/reference_feed_bridge.py', import.meta.url),
)
const DEFAULT_FOUNDATION_ROOT = fileURLToPath(
  new URL('../../../packages/noticepilot-knu-crawler/', import.meta.url),
)

export class ReferenceFeedGatewayError extends Error {
  constructor(code = 'unavailable') {
    super('Reference feed gateway request failed.')
    this.name = 'ReferenceFeedGatewayError'
    this.code = code
  }
}

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

export class PythonReferenceFeedGateway {
  constructor({
    pythonCommand = process.env.NOTICEPILOT_PYTHON || 'python3',
    bridgePath = DEFAULT_BRIDGE_PATH,
    foundationRoot = DEFAULT_FOUNDATION_ROOT,
    bridgeArgs = [],
    bridgeEnvironment = {},
    requestTimeoutMs = 30_000,
    maxQueuedRequests = 2,
    queueWaitTimeoutMs = 5_000,
    spawnProcess = spawn,
  } = {}) {
    if (!Number.isInteger(requestTimeoutMs) || requestTimeoutMs <= 0) {
      throw new TypeError('requestTimeoutMs must be a positive integer')
    }
    if (!Number.isInteger(maxQueuedRequests) || maxQueuedRequests < 0) {
      throw new TypeError('maxQueuedRequests must be a non-negative integer')
    }
    if (!Number.isInteger(queueWaitTimeoutMs) || queueWaitTimeoutMs <= 0) {
      throw new TypeError('queueWaitTimeoutMs must be a positive integer')
    }
    this.pythonCommand = pythonCommand
    this.bridgePath = bridgePath
    this.foundationRoot = foundationRoot
    this.bridgeArgs = [...bridgeArgs]
    this.bridgeEnvironment = { ...bridgeEnvironment }
    this.requestTimeoutMs = requestTimeoutMs
    this.maxQueuedRequests = maxQueuedRequests
    this.queueWaitTimeoutMs = queueWaitTimeoutMs
    this.spawnProcess = spawnProcess
    this.child = null
    this.lines = null
    this.pending = new Map()
    this.queue = []
    this.writeBlocked = false
    this.waitingForChildExit = false
    this.nextRequestId = 1
    this.closed = false
  }

  _failPending(code = 'unavailable', child = null) {
    for (const [id, pending] of this.pending.entries()) {
      if (child !== null && pending.child !== child) {
        continue
      }
      const { reject, timer } = pending
      clearTimeout(timer)
      this.pending.delete(id)
      reject(new ReferenceFeedGatewayError(code))
    }
  }

  _failQueue(code = 'unavailable') {
    for (const queued of this.queue.splice(0)) {
      clearTimeout(queued.timer)
      queued.reject(new ReferenceFeedGatewayError(code))
    }
  }

  _failAll(code = 'unavailable') {
    this._failPending(code)
    this._failQueue(code)
  }

  _stopChild(child, code = 'unavailable') {
    this._failPending(code, child)
    if (this.child === child) {
      this.waitingForChildExit = true
      child.kill()
    }
  }

  _handleLine(line, child) {
    if (child !== this.child) {
      return
    }
    let message
    try {
      message = JSON.parse(line)
    } catch {
      this._stopChild(child)
      return
    }

    if (!isRecord(message) || typeof message.id !== 'string') {
      this._stopChild(child)
      return
    }
    const pending = this.pending.get(message.id)
    if (!pending) {
      return
    }

    clearTimeout(pending.timer)
    this.pending.delete(message.id)
    if (message.ok === true && isRecord(message.result)) {
      pending.resolve(message.result)
    } else {
      const code = isRecord(message.error) ? message.error.code : 'unavailable'
      pending.reject(
        new ReferenceFeedGatewayError(
          typeof code === 'string' ? code : 'unavailable',
        ),
      )
    }
    this._dispatchNext()
  }

  _ensureChild() {
    if (this.closed) {
      throw new ReferenceFeedGatewayError()
    }
    if (this.child && !this.child.killed && this.child.exitCode === null) {
      return this.child
    }

    const child = this.spawnProcess(
      this.pythonCommand,
      [
        '-B',
        this.bridgePath,
        '--foundation-root',
        this.foundationRoot,
        ...this.bridgeArgs,
      ],
      {
        stdio: ['pipe', 'pipe', 'pipe'],
        env: {
          ...process.env,
          ...this.bridgeEnvironment,
          PYTHONDONTWRITEBYTECODE: '1',
        },
      },
    )
    this.child = child
    this.lines = createInterface({ input: child.stdout })
    this.lines.on('line', (line) => this._handleLine(line, child))

    // Do not forward bridge stderr: public errors and application logs must not
    // accidentally capture capability-bearing request context.
    child.stderr.resume()
    child.once('error', () => this._stopChild(child))
    let finalized = false
    const finalizeChild = () => {
      if (finalized) return
      finalized = true
      this._failPending('unavailable', child)
      if (this.child === child) {
        this.lines?.close()
        this.child = null
        this.lines = null
        this.writeBlocked = false
        this.waitingForChildExit = false
        this._dispatchNext()
      }
    }
    child.once('exit', finalizeChild)
    child.once('close', finalizeChild)
    return child
  }

  _dispatch(entry) {
    let child
    try {
      child = this._ensureChild()
    } catch (error) {
      entry.reject(error)
      this._dispatchNext()
      return
    }

    let payload
    try {
      payload = JSON.stringify({ id: entry.id, method: entry.method, params: entry.params }) + '\n'
    } catch {
      entry.reject(new ReferenceFeedGatewayError('invalid_request'))
      this._dispatchNext()
      return
    }

    const timer = setTimeout(() => {
      const pending = this.pending.get(entry.id)
      if (!pending) return
      this.pending.delete(entry.id)
      pending.reject(new ReferenceFeedGatewayError('timeout'))
      this.waitingForChildExit = true
      child.kill()
    }, this.requestTimeoutMs)
    timer.unref?.()
    this.pending.set(entry.id, { ...entry, child, timer })

    try {
      const writable = child.stdin.write(payload, (error) => {
        if (!error) return
        const pending = this.pending.get(entry.id)
        if (!pending) return
        clearTimeout(pending.timer)
        this.pending.delete(entry.id)
        pending.reject(new ReferenceFeedGatewayError())
        this.waitingForChildExit = true
        child.kill()
      })
      if (!writable) {
        this.writeBlocked = true
        child.stdin.once('drain', () => {
          if (this.child !== child) return
          this.writeBlocked = false
          this._dispatchNext()
        })
      }
    } catch {
      clearTimeout(timer)
      this.pending.delete(entry.id)
      entry.reject(new ReferenceFeedGatewayError())
      this.waitingForChildExit = true
      child.kill()
    }
  }

  _dispatchNext() {
    if (
      this.closed ||
      this.waitingForChildExit ||
      this.writeBlocked ||
      this.pending.size > 0 ||
      this.queue.length === 0
    ) {
      return
    }
    const entry = this.queue.shift()
    clearTimeout(entry.timer)
    this._dispatch(entry)
  }

  _request(method, params) {
    if (this.closed) {
      return Promise.reject(new ReferenceFeedGatewayError())
    }
    const id = `reference-feed-${this.nextRequestId++}`
    return new Promise((resolve, reject) => {
      const entry = { id, method, params, reject, resolve, timer: null }
      if (
        this.pending.size === 0 &&
        !this.waitingForChildExit &&
        !this.writeBlocked
      ) {
        this._dispatch(entry)
        return
      }
      if (this.queue.length >= this.maxQueuedRequests) {
        reject(new ReferenceFeedGatewayError('overloaded'))
        return
      }
      entry.timer = setTimeout(() => {
        const index = this.queue.indexOf(entry)
        if (index === -1) return
        this.queue.splice(index, 1)
        reject(new ReferenceFeedGatewayError('overloaded'))
      }, this.queueWaitTimeoutMs)
      entry.timer.unref?.()
      this.queue.push(entry)
    })
  }

  async provisionReferenceFeed() {
    const result = await this._request('provision_reference', {})
    const expectedKeys = new Set([
      'schemaVersion',
      'calendarName',
      'eventCount',
      'tokenPrefix',
      'subscriptionPath',
      'expiresOnServerRestart',
    ])
    if (
      Object.keys(result).length !== expectedKeys.size ||
      Object.keys(result).some((key) => !expectedKeys.has(key)) ||
      result.schemaVersion !== 'noticepilot.referenceSubscriptionFeed.v0.1' ||
      typeof result.calendarName !== 'string' ||
      !Number.isInteger(result.eventCount) ||
      typeof result.tokenPrefix !== 'string' ||
      typeof result.subscriptionPath !== 'string' ||
      result.expiresOnServerRestart !== true
    ) {
      throw new ReferenceFeedGatewayError()
    }
    return result
  }

  async renderFeed({ feedId, token, ifNoneMatch = null }) {
    const result = await this._request('render_feed', {
      feedId,
      token,
      ifNoneMatch,
    })
    if (
      !Number.isInteger(result.statusCode) ||
      !isRecord(result.headers) ||
      typeof result.bodyBase64 !== 'string'
    ) {
      throw new ReferenceFeedGatewayError()
    }
    return {
      statusCode: result.statusCode,
      headers: result.headers,
      body: Buffer.from(result.bodyBase64, 'base64'),
    }
  }

  async close() {
    if (this.closed) {
      return
    }
    this.closed = true
    this._failAll()
    const child = this.child
    if (!child || child.exitCode !== null) {
      return
    }

    await new Promise((resolve) => {
      let finished = false
      const finish = () => {
        if (finished) return
        finished = true
        resolve()
      }
      child.once('exit', finish)
      child.once('close', finish)
      child.kill()
      const timer = setTimeout(() => {
        child.kill('SIGKILL')
        resolve()
      }, 2_000)
      timer.unref?.()
    })
  }
}

export function createPythonReferenceFeedGateway(options) {
  return new PythonReferenceFeedGateway(options)
}
