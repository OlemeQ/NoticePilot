import { execFileSync, spawn, spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync } from 'node:fs'
import { isIP, isIPv4 } from 'node:net'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createCalendarDiagnosticWriter, emitCalendarDiagnostic } from '../../shared/calendarDiagnostics.js'

const repositoryRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const caddyfile = join(repositoryRoot, 'deploy/caddy/Caddyfile.published-lan')
const fixedPort = 28443
const privateRuntimeSegments = [
  'Library',
  'Application Support',
  'NoticePilot',
  'published-notice',
  'lan-caddy',
]
const probeRuntimeSegments = ['Library', 'Application Support', 'NoticePilot', 'lan-probe-caddy']

function fail(message) {
  process.stderr.write(`Published-notice LAN Caddy launch rejected: ${message}\n`)
  process.exitCode = 1
}

function ipv4ToInteger(address) {
  return address
    .split('.')
    .reduce((value, octet) => ((value << 8) | Number(octet)) >>> 0, 0)
}

function integerToIpv4(value) {
  return [24, 16, 8, 0].map((shift) => (value >>> shift) & 0xff).join('.')
}

function privatePrefixLength(address) {
  const value = ipv4ToInteger(address)
  if (((value & 0xff000000) >>> 0) === 0x0a000000) return 8
  if (((value & 0xfff00000) >>> 0) === 0xac100000) return 12
  if (((value & 0xffff0000) >>> 0) === 0xc0a80000) return 16
  return null
}

export function validateLocalHostName(value) {
  if (
    typeof value !== 'string' ||
    !/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/.test(value)
  ) {
    throw new Error('LocalHostName must be one safe 1-63 character DNS label')
  }
  return `${value}.local`
}

export function validatePrivateWifiIpv4(value) {
  if (typeof value !== 'string' || !isIPv4(value) || privatePrefixLength(value) === null) {
    throw new Error('Wi-Fi IPv4 must be a valid RFC1918 address')
  }
  return value
}

export function parseWifiLinkLocalIpv6(interfaceState, wifiDevice) {
  if (typeof interfaceState !== 'string' || !/^[A-Za-z0-9._-]+$/.test(wifiDevice)) {
    throw new Error('Wi-Fi IPv6 state is invalid')
  }

  const linkLocalAddresses = []
  const matcher = /^\s*inet6\s+([0-9A-Fa-f:]+)%([A-Za-z0-9._-]+)\s+prefixlen\s+\d+/gm
  for (const match of interfaceState.matchAll(matcher)) {
    const [, address, zone] = match
    if (isIP(address) !== 6 || !/^fe[89ab][0-9a-f:]*$/i.test(address)) continue
    if (zone !== wifiDevice) {
      throw new Error('Wi-Fi IPv6 link-local zone does not match the active Wi-Fi interface')
    }
    linkLocalAddresses.push(`${address.toLowerCase()}%${zone}`)
  }

  if (linkLocalAddresses.length !== 1) {
    throw new Error('Wi-Fi IPv6 state must contain exactly one link-local address')
  }
  return linkLocalAddresses[0]
}

export function validateSubnetMask(value) {
  if (typeof value !== 'string' || !isIPv4(value)) {
    throw new Error('Wi-Fi subnet mask must be a valid contiguous IPv4 mask')
  }

  const mask = ipv4ToInteger(value)
  const inverted = (~mask) >>> 0
  if ((inverted & (inverted + 1)) !== 0) {
    throw new Error('Wi-Fi subnet mask must be contiguous')
  }
  return Math.clz32(inverted)
}

export function computeCurrentWifiCidr(address, mask) {
  const ipv4 = validatePrivateWifiIpv4(address)
  const prefix = validateSubnetMask(mask)
  const privateMinimum = privatePrefixLength(ipv4)
  if (prefix < privateMinimum) {
    throw new Error('Wi-Fi subnet must stay within its RFC1918 range')
  }

  const networkMask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0
  const network = integerToIpv4((ipv4ToInteger(ipv4) & networkMask) >>> 0)
  return `${network}/${prefix}`
}

export function parsePublishedNoticeLanCommand(argv) {
  if (argv.length !== 3 || !['validate', 'run', 'supervise'].includes(argv[2])) {
    throw new Error('usage: node run-published-notice-lan-caddy.mjs <validate|run|supervise>')
  }
  return argv[2]
}

function commandOutput(command, args) {
  try {
    return execFileSync(command, args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim()
  } catch {
    throw new Error(`${command} could not determine current Wi-Fi state`)
  }
}

export function findWifiDevice(hardwarePorts) {
  const match = /^Hardware Port: Wi-Fi\r?\nDevice: ([A-Za-z0-9._-]+)$/m.exec(hardwarePorts)
  if (!match) {
    throw new Error('Wi-Fi hardware device could not be found')
  }
  return match[1]
}

export function discoverPublishedNoticeLanEnvironment({ output = commandOutput } = {}) {
  const discoverStage = (stage, operation) => {
    try { return operation() } catch {
      const error = new Error('Wi-Fi discovery failed')
      error.stage = stage
      throw error
    }
  }
  const wifiDevice = discoverStage('wifi_device', () => findWifiDevice(output('networksetup', ['-listallhardwareports'])))
  const ipv4 = discoverStage('ipv4', () => validatePrivateWifiIpv4(output('ipconfig', ['getifaddr', wifiDevice])))
  const cidr = discoverStage('subnet', () => computeCurrentWifiCidr(ipv4, output('ipconfig', ['getoption', wifiDevice, 'subnet_mask'])))
  const ipv6Bind = discoverStage('ipv6', () => parseWifiLinkLocalIpv6(output('ifconfig', [wifiDevice]), wifiDevice))
  const host = discoverStage('hostname', () => validateLocalHostName(output('scutil', ['--get', 'LocalHostName'])))
  return Object.freeze({ wifiDevice, ipv4, cidr, ipv6Bind, host, port: fixedPort })
}

export function serializePublishedNoticeLanIdentity(network) {
  const required = ['wifiDevice', 'ipv4', 'cidr', 'ipv6Bind', 'host', 'port']
  if (!network || required.some((key) => network[key] === undefined)) {
    throw new Error('published-notice LAN identity is incomplete')
  }
  return required.map((key) => String(network[key])).join('|')
}

export class PublishedNoticeLanSupervisor {
  constructor({ discover, startChild, stopChild, now = Date.now, diagnose, outageGraceMs = 30000, retryBaseMs = 5000, retryMaxMs = 60000 }) {
    if (typeof discover !== 'function' || typeof startChild !== 'function' || typeof stopChild !== 'function') {
      throw new Error('published-notice LAN supervisor dependencies are invalid')
    }
    if (!Number.isInteger(outageGraceMs) || outageGraceMs < 0 || outageGraceMs > 60000) {
      throw new Error('published-notice LAN outage grace is invalid')
    }
    this.discover = discover
    this.startChild = startChild
    this.stopChild = stopChild
    this.now = now
    this.diagnose = diagnose
    this.unavailableSince = null
    this.failureStage = null
    this.outageGraceMs = outageGraceMs
    this.retryBaseMs = retryBaseMs
    this.retryMaxMs = retryMaxMs
    this.child = null
    this.activeIdentity = null
    this.candidate = null
    this.retryNotBefore = 0
    this.retryCount = 0
    this.stopped = false
  }

  async reconcile() {
    if (this.stopped) return 'stopped'

    let network
    try {
      network = this.discover()
    } catch (error) {
      this.recordUnavailable(error)
      this.candidate = null
      if (
        this.child &&
        this.now() - this.unavailableSince < this.outageGraceMs
      ) {
        return 'grace'
      }
      await this.stopOwnedChild('discovery_failed')
      this.activeIdentity = null
      return 'unavailable'
    }

    if (this.unavailableSince !== null) {
      this.record({ event: 'network_recovered', durationMs: Math.max(0, this.now() - this.unavailableSince) })
      this.unavailableSince = null
      this.failureStage = null
    }
    const identity = serializePublishedNoticeLanIdentity(network)
    if (!this.child) {
      if (this.now() < this.retryNotBefore) return 'backoff'
      await this.activate(network, identity)
      return 'started'
    }
    if (this.activeIdentity === identity) {
      this.candidate = null
      return 'unchanged'
    }
    if (!this.candidate || this.candidate.identity !== identity) {
      this.candidate = { identity, network }
      return 'pending_change'
    }

    const stable = this.candidate
    this.candidate = null
    this.record({ event: 'identity_changed', reason: 'identity_changed' })
    await this.stopOwnedChild('identity_changed')
    this.activeIdentity = null
    let confirmed
    try {
      confirmed = this.discover()
    } catch (error) {
      this.recordUnavailable(error)
      return 'unavailable'
    }
    if (serializePublishedNoticeLanIdentity(confirmed) !== stable.identity) {
      this.candidate = { identity: serializePublishedNoticeLanIdentity(confirmed), network: confirmed }
      return 'pending_change'
    }
    await this.activate(confirmed, stable.identity)
    return 'replaced'
  }

  childExited(child) {
    if (this.stopped || child !== this.child) return
    this.child = null
    this.retryCount = Math.min(this.retryCount + 1, 8)
    this.retryNotBefore = this.now() + Math.min(
      this.retryBaseMs * (2 ** (this.retryCount - 1)),
      this.retryMaxMs,
    )
    this.record({ event: 'child_exited', reason: 'unexpected_exit', retryMs: Math.max(0, this.retryNotBefore - this.now()) })
  }

  record(record) {
    emitCalendarDiagnostic(this.diagnose, record)
  }

  recordUnavailable(error) {
    const stage = ['wifi_device', 'ipv4', 'subnet', 'ipv6', 'hostname'].includes(error?.stage) ? error.stage : 'unknown'
    if (this.unavailableSince === null) this.unavailableSince = this.now()
    if (this.failureStage !== stage) {
      this.record({
        event: 'network_unavailable',
        reason: 'discovery_failed',
        stage,
        retryMs: this.outageGraceMs,
      })
    }
    this.failureStage = stage
  }

  async shutdown() {
    this.stopped = true
    this.candidate = null
    await this.stopOwnedChild('shutdown')
    this.activeIdentity = null
  }

  async activate(network, identity) {
    this.record({ event: 'child_start_requested' })
    const child = await this.startChild(network)
    this.child = child
    this.activeIdentity = identity
    this.retryCount = 0
    this.retryNotBefore = 0
  }

  async stopOwnedChild(reason) {
    if (!this.child) return
    const child = this.child
    this.child = null
    this.record({ event: 'child_stop_requested', reason })
    await this.stopChild(child)
  }
}

export function findCaddyRootCertificatePath(runtimeRoot) {
  const candidates = [
    join(runtimeRoot, 'data', 'caddy', 'pki', 'authorities', 'local', 'root.crt'),
    join(runtimeRoot, 'pki', 'authorities', 'local', 'root.crt'),
    join(runtimeRoot, 'share', 'caddy', 'pki', 'authorities', 'local', 'root.crt'),
  ]
  return candidates.find((candidate) => existsSync(candidate)) ?? null
}

function certificateFingerprint(runtimeRoot) {
  const path = findCaddyRootCertificatePath(runtimeRoot)
  return path
    ? createHash('sha256').update(readFileSync(path)).digest('hex')
    : null
}

function oldProbeStateIsActive(probeRuntimeRoot) {
  const inspection = spawnSync('lsof', ['-Fpc', '+D', probeRuntimeRoot], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'ignore'],
  })
  if (inspection.error) {
    throw new Error('could not safely determine whether the prior Caddy state is active')
  }
  if (inspection.status === 0) return inspection.stdout.trim() !== ''
  if (inspection.status === 1) return false
  throw new Error('could not safely determine whether the prior Caddy state is active')
}

function prepareCaddyRuntimeState(home) {
  const runtimeRoot = join(home, ...privateRuntimeSegments)
  const probeRuntimeRoot = join(home, ...probeRuntimeSegments)
  const finalExists = existsSync(runtimeRoot)
  const probeExists = existsSync(probeRuntimeRoot)

  if (probeExists && finalExists) {
    throw new Error('both prior probe and final Caddy state exist; refusing to choose or overwrite either state')
  }
  if (probeExists && !finalExists) {
    if (portIsOccupied() || oldProbeStateIsActive(probeRuntimeRoot)) {
      throw new Error('prior probe Caddy state is active; refusing to move it')
    }
    const before = certificateFingerprint(probeRuntimeRoot)
    renameSync(probeRuntimeRoot, runtimeRoot)
    const after = certificateFingerprint(runtimeRoot)
    if (before !== after) {
      throw new Error('Caddy root certificate fingerprint changed while preserving prior state')
    }
  }

  mkdirSync(runtimeRoot, { recursive: true, mode: 0o700 })
  chmodSync(runtimeRoot, 0o700)
  return Object.freeze({ runtimeRoot, rootFingerprint: certificateFingerprint(runtimeRoot) })
}

function portIsOccupied() {
  const inspection = spawnSync('lsof', ['-nP', '-iTCP:28443', '-sTCP:LISTEN', '-Fpc'], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'ignore'],
  })
  if (inspection.error || ![0, 1].includes(inspection.status)) {
    throw new Error('could not determine whether TCP 28443 is available')
  }
  return inspection.status === 0 && inspection.stdout.trim() !== ''
}

function caddyEnvironment(network, runtimeRoot) {
  return {
    PATH: process.env.PATH ?? '',
    ...(process.env.HOME ? { HOME: process.env.HOME } : {}),
    NOTICEPILOT_PUBLISHED_LAN_HOST: network.host,
    NOTICEPILOT_PUBLISHED_LAN_CIDR: network.cidr,
    NOTICEPILOT_PUBLISHED_LAN_IPV6_BIND: network.ipv6Bind,
    XDG_CONFIG_HOME: join(runtimeRoot, 'config'),
    XDG_DATA_HOME: join(runtimeRoot, 'data'),
  }
}

function printSafeStatus(network, runtime) {
  process.stdout.write(`Wi-Fi interface: ${network.wifiDevice}\n`)
  process.stdout.write(`Wi-Fi IPv4: ${network.ipv4}\n`)
  process.stdout.write(`Wi-Fi CIDR: ${network.cidr}\n`)
  process.stdout.write(`Wi-Fi IPv6 link-local: ${network.ipv6Bind}\n`)
  process.stdout.write(`LAN hostname: ${network.host}\n`)
  process.stdout.write(`LAN HTTPS port: ${network.port}\n`)
  process.stdout.write(`Caddy runtime state: ${runtime.runtimeRoot}\n`)
  if (runtime.rootFingerprint) {
    process.stdout.write(`Caddy root SHA-256: ${runtime.rootFingerprint}\n`)
  }
}

function spawnCaddy(network, runtime, { onExit, onError } = {}) {
  if (portIsOccupied()) {
    throw new Error('blocked_port_ownership')
  }
  const child = spawn('caddy', ['run', '--config', caddyfile, '--adapter', 'caddyfile'], {
    env: caddyEnvironment(network, runtime.runtimeRoot),
    stdio: 'inherit',
  })
  if (onError) child.on('error', onError)
  if (onExit) child.on('exit', onExit)
  return child
}

function stopOwnedCaddy(child, timeoutMs = 10000) {
  return new Promise((resolve) => {
    if (!child || child.exitCode !== null || child.signalCode !== null) {
      resolve()
      return
    }
    const timer = setTimeout(() => {
      if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL')
      resolve()
    }, timeoutMs)
    child.once('exit', () => {
      clearTimeout(timer)
      resolve()
    })
    child.kill('SIGTERM')
  })
}

function sleep(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds))
}

async function superviseLauncher(runtime) {
  const diagnose = createCalendarDiagnosticWriter({ directory: join(dirname(runtime.runtimeRoot), 'diagnostics'), channel: 'lan' })
  let supervisor
  supervisor = new PublishedNoticeLanSupervisor({
    discover: discoverPublishedNoticeLanEnvironment,
    diagnose,
    startChild(network) {
      printSafeStatus(network, runtime)
      let child
      child = spawnCaddy(network, runtime, {
        onExit: () => supervisor.childExited(child),
        onError: () => supervisor.childExited(child),
      })
      return child
    },
    stopChild: stopOwnedCaddy,
  })
  let shuttingDown = false
  const shutdown = async () => {
    if (shuttingDown) return
    shuttingDown = true
    await supervisor.shutdown()
  }
  process.once('SIGTERM', shutdown)
  process.once('SIGINT', shutdown)
  while (!supervisor.stopped) {
    try {
      await supervisor.reconcile()
    } catch {
      diagnose({ event: 'supervisor_error', reason: 'launch_failed' })
    }
    if (!supervisor.stopped) await sleep(5000)
  }
}

async function runLauncher() {
  const mode = parsePublishedNoticeLanCommand(process.argv)
  const home = process.env.HOME
  if (!home) {
    throw new Error('HOME is required for private Caddy state')
  }
  process.umask(0o077)
  const runtime = prepareCaddyRuntimeState(home)
  if (mode === 'supervise') {
    await superviseLauncher(runtime)
    return
  }
  const network = discoverPublishedNoticeLanEnvironment()
  printSafeStatus(network, runtime)
  if (mode === 'validate') {
    const child = spawn('caddy', ['validate', '--config', caddyfile, '--adapter', 'caddyfile'], {
      env: caddyEnvironment(network, runtime.runtimeRoot),
      stdio: 'inherit',
    })
    child.on('error', (error) => fail(error.message))
    child.on('exit', (code, signal) => {
      if (signal) fail(`Caddy exited from signal ${signal}`)
      else process.exitCode = code ?? 1
    })
    return
  }
  const child = spawnCaddy(network, runtime)
  child.on('error', (error) => fail(error.message))
  child.on('exit', (code, signal) => {
    if (signal) {
      fail(`Caddy exited from signal ${signal}`)
    } else {
      process.exitCode = code ?? 1
    }
  })
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  runLauncher().catch((error) => {
    fail(error.message)
  })
}
