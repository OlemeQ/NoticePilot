import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import * as lanLauncher from '../../../scripts/deployment/run-published-notice-lan-caddy.mjs'

import {
  computeCurrentWifiCidr,
  discoverPublishedNoticeLanEnvironment,
  findCaddyRootCertificatePath,
  parsePublishedNoticeLanCommand,
  parseWifiLinkLocalIpv6,
  validateLocalHostName,
  validatePrivateWifiIpv4,
  validateSubnetMask,
} from '../../../scripts/deployment/run-published-notice-lan-caddy.mjs'

const repositoryRoot = fileURLToPath(new URL('../../../', import.meta.url))

async function read(relativePath) {
  return readFile(new URL(relativePath, `file://${repositoryRoot}/`), 'utf8')
}

test('PUBLISHED-LAN-00 exposes only the current-LAN published calendar route over internal HTTPS', async () => {
  const caddyfile = await read('deploy/caddy/Caddyfile.published-lan')
  const calendarMatcher = '^/calendar/published/[A-Za-z0-9_-]{32,256}\\.ics$'
  const calendarMatcherBlock = caddyfile.match(/@calendar \{\n(?<rules>(?:[^\n]*\n)+?)\}/)

  assert.match(caddyfile, /^\{[\s\S]*admin 127\.0\.0\.1:2019/m)
  assert.match(caddyfile, /auto_https disable_redirects/)
  assert.match(caddyfile, /^\s*skip_install_trust$/m)
  assert.match(caddyfile, /servers \{\s+protocols h1 h2\s+\}/m)
  assert.doesNotMatch(caddyfile, /protocols[^\n]*h3/)
  assert.match(caddyfile, /^https:\/\/\{\$NOTICEPILOT_PUBLISHED_LAN_HOST\}:28443 \{$/m)
  assert.match(caddyfile, /^\s*bind 0\.0\.0\.0 \{\$NOTICEPILOT_PUBLISHED_LAN_IPV6_BIND\}$/m)
  assert.match(caddyfile, /^\s*tls internal$/m)
  assert.ok(calendarMatcherBlock)
  const calendarMatcherRules = calendarMatcherBlock.groups?.rules ?? ''
  assert.match(calendarMatcherRules, /^\s*method GET HEAD$/m)
  assert.match(
    calendarMatcherRules,
    /^\s*remote_ip \{\$NOTICEPILOT_PUBLISHED_LAN_CIDR\} fe80::\/10 127\.0\.0\.0\/8 ::1\/128$/m,
  )
  assert.ok(calendarMatcherRules.includes(`vars_regexp {http.request.uri} ${calendarMatcher}`))
  assert.match(caddyfile, /reverse_proxy 127\.0\.0\.1:18766/)
  assert.equal((caddyfile.match(/^\s*reverse_proxy\b/gm) || []).length, 1)
  assert.match(caddyfile, /header_up -Authorization/)
  assert.match(caddyfile, /header_up -Cookie/)
  assert.match(caddyfile, /header_up -Forwarded/)
  assert.match(caddyfile, /header_up -Proxy-Authorization/)
  assert.match(caddyfile, /header_up -Referer/)
  assert.match(caddyfile, /respond "not found" 404/)
  assert.match(caddyfile, /handle_errors \{[\s\S]*respond "temporarily unavailable" 503/)
  assert.equal((caddyfile.match(/header Retry-After "300"/g) || []).length, 2)
  assert.match(caddyfile, /request>uri replace \[REDACTED\]/)
  assert.match(caddyfile, /request>headers>Authorization delete/)
  assert.match(caddyfile, /request>headers>Cookie delete/)
  assert.match(caddyfile, /request>headers>Referer delete/)
  assert.equal((caddyfile.match(/^\s*log\b/gm) || []).length, 1)
  assert.doesNotMatch(caddyfile, /remote_ip private_ranges|Strict-Transport-Security|^\s*(?:redir|handle_path)\b|\/api\//m)
  assert.doesNotMatch(caddyfile, /(?:^|\s)remote_ip[^\n]*(?:2000::|fc00::|::\/0|127\.0\.0\.0\/0)/m)
  assert.doesNotMatch(caddyfile, /calendar\/postgres|calendar\/\(\?:|NOTICEPILOT_LAN_|NOTICEPILOT_PUBLIC_HOST/)
})

test('PUBLISHED-LAN-01 validates a safe Bonjour label without accepting configuration injection', () => {
  assert.equal(validateLocalHostName('NoticePilot-Mac'), 'NoticePilot-Mac.local')
  for (const value of ['', '.local', 'has space', 'host;respond', '-leading', 'trailing-', 'a'.repeat(64)]) {
    assert.throws(() => validateLocalHostName(value), /LocalHostName/)
  }
})

test('PUBLISHED-LAN-02 accepts RFC1918 Wi-Fi IPv4 and rejects non-private addresses', () => {
  for (const value of ['10.0.1.7', '172.16.12.7', '192.168.0.11']) {
    assert.equal(validatePrivateWifiIpv4(value), value)
  }
  for (const value of ['127.0.0.1', '169.254.1.2', '203.0.113.10', '999.1.1.1', '192.168.1', '']) {
    assert.throws(() => validatePrivateWifiIpv4(value), /RFC1918|IPv4/)
  }
})

test('PUBLISHED-LAN-03 accepts contiguous masks and derives canonical current-Wi-Fi subnets', () => {
  assert.equal(validateSubnetMask('255.255.255.0'), 24)
  assert.equal(validateSubnetMask('255.255.0.0'), 16)
  assert.equal(computeCurrentWifiCidr('192.168.0.11', '255.255.255.0'), '192.168.0.0/24')
  assert.equal(computeCurrentWifiCidr('10.12.3.4', '255.0.0.0'), '10.0.0.0/8')
  assert.equal(computeCurrentWifiCidr('172.20.3.4', '255.240.0.0'), '172.16.0.0/12')
  for (const value of ['255.0.255.0', '255.255.255.1', '255.255.255.256', '']) {
    assert.throws(() => validateSubnetMask(value), /subnet mask/)
  }
})

test('PUBLISHED-LAN-04 derives exactly one Wi-Fi-scoped IPv6 link-local bind', () => {
  const interfaceState = [
    'en0: flags=8863<UP,BROADCAST,RUNNING,SIMPLEX,MULTICAST> mtu 1500',
    '  inet6 fe80::c2:960:8d76:7318%en0 prefixlen 64 secured scopeid 0xc',
    '  inet 192.168.0.11 netmask 0xffffff00 broadcast 192.168.0.255',
  ].join('\n')

  assert.equal(
    parseWifiLinkLocalIpv6(interfaceState, 'en0'),
    'fe80::c2:960:8d76:7318%en0',
  )
  const environment = discoverPublishedNoticeLanEnvironment({
    output(command, args) {
      if (command === 'networksetup') return 'Hardware Port: Wi-Fi\nDevice: en0\n'
      if (command === 'ipconfig' && args[0] === 'getifaddr') return '192.168.0.11'
      if (command === 'ipconfig' && args[0] === 'getoption') return '255.255.255.0'
      if (command === 'ifconfig' && args[0] === 'en0') return interfaceState
      if (command === 'scutil') return 'NoticePilot-Mac'
      throw new Error(`unexpected command ${command}`)
    },
  })
  assert.equal(environment.ipv6Bind, 'fe80::c2:960:8d76:7318%en0')
})

test('PUBLISHED-LAN-05 fails closed for missing, global, ambiguous, or other-interface Wi-Fi IPv6 state', () => {
  for (const interfaceState of [
    'en0: flags=8863<UP> mtu 1500',
    '  inet6 2001:db8::1%en0 prefixlen 64',
    '  inet6 fe80::1%en0 prefixlen 64\n  inet6 fe80::2%en0 prefixlen 64',
    '  inet6 fe80::1%en1 prefixlen 64',
  ]) {
    assert.throws(() => parseWifiLinkLocalIpv6(interfaceState, 'en0'), /Wi-Fi IPv6/)
  }
})

function lanNetwork({ ipv4 = '192.168.0.11', cidr = '192.168.0.0/24', ipv6Bind = 'fe80::1%en0' } = {}) {
  return Object.freeze({ wifiDevice: 'en0', ipv4, cidr, ipv6Bind, host: 'NoticePilot-Mac.local', port: 28443 })
}

function supervisorFixture(observations, options = {}) {
  assert.equal(typeof lanLauncher.PublishedNoticeLanSupervisor, 'function')
  const starts = []
  const stops = []
  let now = 0
  const supervisor = new lanLauncher.PublishedNoticeLanSupervisor({
    discover() {
      const observation = observations.shift()
      if (observation instanceof Error) throw observation
      return observation
    },
    async startChild(network) {
      const child = { network }
      starts.push(child)
      return child
    },
    async stopChild(child) {
      stops.push(child)
    },
    now: () => now,
    retryBaseMs: 100,
    retryMaxMs: 400,
    ...options,
  })
  return {
    supervisor,
    starts,
    stops,
    advance(milliseconds) { now += milliseconds },
  }
}

test('LAN diagnostics identify discovery failure once and measure recovery without logging addresses', async () => {
  const records = []
  let stops = 0
  let clock = 0
  let available = true
  const supervisor = new lanLauncher.PublishedNoticeLanSupervisor({
    now: () => clock,
    diagnose: (record) => records.push(record),
    discover() { if (!available) throw new Error('SECRET'); return lanNetwork() },
    startChild: async () => ({}),
    stopChild: async () => { stops += 1 },
  })
  await supervisor.reconcile()
  clock = 1000
  available = false
  await supervisor.reconcile()
  await supervisor.reconcile()
  clock = 6000
  available = true
  await supervisor.reconcile()
  assert.equal(records.filter((r) => r.event === 'network_unavailable').length, 1)
  assert.equal(records.find((r) => r.event === 'network_unavailable').retryMs, 30_000)
  assert.equal(records.find((r) => r.event === 'network_recovered').durationMs, 5000)
  assert.equal(stops, 0)
  assert.doesNotMatch(JSON.stringify(records), /SECRET|192\.168|fe80|NoticePilot-Mac/)
})

test('LAN discovery reports the failing stage without retaining command output', () => {
  assert.throws(() => discoverPublishedNoticeLanEnvironment({
    output(command) {
      if (command === 'networksetup') return 'Hardware Port: Wi-Fi\nDevice: en0\n'
      throw new Error('SECRET')
    },
  }), (error) => error.stage === 'ipv4' && !String(error).includes('SECRET'))
})

test('LAN diagnostics preserve identity-change, child-exit and shutdown behavior when the sink throws', async () => {
  const records = []
  let network = lanNetwork()
  let child
  const supervisor = new lanLauncher.PublishedNoticeLanSupervisor({
    discover: () => network,
    startChild: async () => { child = {}; return child },
    stopChild: async () => {},
    diagnose(record) { records.push(record); throw new Error('disk unavailable') },
  })
  assert.equal(await supervisor.reconcile(), 'started')
  network = lanNetwork({ ipv4: '192.168.1.5', cidr: '192.168.1.0/24' })
  assert.equal(await supervisor.reconcile(), 'pending_change')
  assert.equal(await supervisor.reconcile(), 'replaced')
  supervisor.childExited(child)
  assert.equal(await supervisor.reconcile(), 'backoff')
  await supervisor.shutdown()
  assert.equal(await supervisor.reconcile(), 'stopped')
  assert.ok(records.some((r) => r.event === 'child_stop_requested' && r.reason === 'identity_changed'))
  assert.ok(records.some((r) => r.event === 'child_exited' && r.retryMs > 0))
})

test('PUBLISHED-LAN-06 serializes every validated active-Wi-Fi identity field', () => {
  assert.equal(typeof lanLauncher.serializePublishedNoticeLanIdentity, 'function')
  assert.equal(
    lanLauncher.serializePublishedNoticeLanIdentity(lanNetwork()),
    'en0|192.168.0.11|192.168.0.0/24|fe80::1%en0|NoticePilot-Mac.local|28443',
  )
  assert.notEqual(
    lanLauncher.serializePublishedNoticeLanIdentity(lanNetwork({ ipv6Bind: 'fe80::2%en0' })),
    lanLauncher.serializePublishedNoticeLanIdentity(lanNetwork()),
  )
})

test('PUBLISHED-LAN-07 supervises one child without restarting for the same identity', async () => {
  const fixture = supervisorFixture([lanNetwork(), lanNetwork()])

  await fixture.supervisor.reconcile()
  await fixture.supervisor.reconcile()

  assert.equal(fixture.starts.length, 1)
  assert.equal(fixture.stops.length, 0)
})

test('PUBLISHED-LAN-08 stabilizes a changed identity before replacing its owned child', async () => {
  const original = lanNetwork()
  const replacement = lanNetwork({ ipv4: '192.168.1.8', cidr: '192.168.1.0/24', ipv6Bind: 'fe80::2%en0' })
  const fixture = supervisorFixture([original, replacement, replacement, replacement])

  await fixture.supervisor.reconcile()
  await fixture.supervisor.reconcile()
  assert.equal(fixture.starts.length, 1)
  assert.equal(fixture.stops.length, 0)

  await fixture.supervisor.reconcile()

  assert.equal(fixture.stops.length, 1)
  assert.equal(fixture.starts.length, 2)
  assert.equal(fixture.starts[1].network.ipv4, '192.168.1.8')
})

test('PUBLISHED-LAN-09 preserves its listener through the observed 20-second Wi-Fi discovery gap', async () => {
  const original = lanNetwork()
  const fixture = supervisorFixture([original, new Error('Wi-Fi unavailable'), original])

  assert.equal(await fixture.supervisor.reconcile(), 'started')
  fixture.advance(1_000)
  assert.equal(await fixture.supervisor.reconcile(), 'grace')
  fixture.advance(20_258)
  assert.equal(await fixture.supervisor.reconcile(), 'unchanged')

  assert.equal(fixture.stops.length, 0)
  assert.equal(fixture.starts.length, 1)
})

test('PUBLISHED-LAN-09A stops its listener after the 30-second discovery grace expires', async () => {
  const failure = new Error('Wi-Fi unavailable')
  const fixture = supervisorFixture([lanNetwork(), failure, failure, failure])

  assert.equal(await fixture.supervisor.reconcile(), 'started')
  fixture.advance(1_000)
  assert.equal(await fixture.supervisor.reconcile(), 'grace')
  fixture.advance(29_999)
  assert.equal(await fixture.supervisor.reconcile(), 'grace')
  fixture.advance(1)
  assert.equal(await fixture.supervisor.reconcile(), 'unavailable')

  assert.equal(fixture.stops.length, 1)
  assert.equal(fixture.starts.length, 1)
})

test('PUBLISHED-LAN-10 applies bounded retry after an unexpected owned-child exit and stops cleanly', async () => {
  const fixture = supervisorFixture([lanNetwork(), lanNetwork(), lanNetwork()])

  await fixture.supervisor.reconcile()
  const child = fixture.starts[0]
  fixture.supervisor.childExited(child, { code: 1 })
  await fixture.supervisor.reconcile()
  assert.equal(fixture.starts.length, 1)

  fixture.advance(100)
  await fixture.supervisor.reconcile()
  assert.equal(fixture.starts.length, 2)

  await fixture.supervisor.shutdown()
  assert.equal(fixture.stops.at(-1), fixture.starts[1])
})

test('PUBLISHED-LAN-11 exposes validate, run, and supervise launcher commands only', () => {
  assert.equal(parsePublishedNoticeLanCommand(['node', 'launcher', 'validate']), 'validate')
  assert.equal(parsePublishedNoticeLanCommand(['node', 'launcher', 'run']), 'run')
  assert.equal(parsePublishedNoticeLanCommand(['node', 'launcher', 'supervise']), 'supervise')
  for (const argv of [[], ['node', 'launcher'], ['node', 'launcher', 'status'], ['node', 'launcher', 'validate', 'secret']]) {
    assert.throws(() => parsePublishedNoticeLanCommand(argv), /usage/)
  }
})

test('PUBLISHED-LAN-12 finds the Caddy root certificate in the persisted data tree', () => {
  const directory = mkdtempSync(join(tmpdir(), 'noticepilot-published-lan-'))
  const certificate = join(directory, 'data', 'caddy', 'pki', 'authorities', 'local', 'root.crt')

  try {
    mkdirSync(join(directory, 'data', 'caddy', 'pki', 'authorities', 'local'), { recursive: true })
    writeFileSync(certificate, 'test root certificate')
    assert.equal(findCaddyRootCertificatePath(directory), certificate)
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('PUBLISHED-LAN-13 launcher has a fixed private runtime contract and no capability input surface', async () => {
  const launcher = await read('scripts/deployment/run-published-notice-lan-caddy.mjs')

  assert.match(launcher, /networksetup', \['-listallhardwareports'\]/)
  assert.match(launcher, /ipconfig', \['getifaddr', wifiDevice\]/)
  assert.match(launcher, /ipconfig', \['getoption', wifiDevice, 'subnet_mask'\]/)
  assert.match(launcher, /ifconfig', \[wifiDevice\]/)
  assert.match(launcher, /scutil', \['--get', 'LocalHostName'\]/)
  assert.match(launcher, /'deploy\/caddy\/Caddyfile\.published-lan'/)
  assert.match(launcher, /'Library',\s*'Application Support',\s*'NoticePilot',\s*'published-notice',\s*'lan-caddy'/)
  assert.match(launcher, /NOTICEPILOT_PUBLISHED_LAN_HOST/)
  assert.match(launcher, /NOTICEPILOT_PUBLISHED_LAN_CIDR/)
  assert.match(launcher, /NOTICEPILOT_PUBLISHED_LAN_IPV6_BIND/)
  assert.match(launcher, /XDG_DATA_HOME: join\(runtimeRoot, 'data'\)/)
  assert.match(launcher, /spawn\(\s*'caddy'/)
  assert.doesNotMatch(launcher, /shell:\s*true|\.\.\.process\.env|TOKEN|CAPABILITY|ADMIN_KEY|PASSWORD|SECRET|pkill|killall/)

  const result = spawnSync(process.execPath, [
    'scripts/deployment/run-published-notice-lan-caddy.mjs',
    'unexpected',
  ], { cwd: repositoryRoot, encoding: 'utf8' })
  assert.notEqual(result.status, 0)
  assert.match(result.stderr, /usage/)
})
