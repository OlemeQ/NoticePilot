import assert from 'node:assert/strict'
import {
  chmodSync,
  existsSync,
  mkdtempSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { delimiter, join } from 'node:path'
import { spawn, spawnSync } from 'node:child_process'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const caddyfilePath = new URL('../deploy/public/Caddyfile', import.meta.url)
const dockerfilePath = new URL('../Dockerfile', import.meta.url)
const dockerignorePath = new URL('../.dockerignore', import.meta.url)
const entrypointPath = new URL('../deploy/public/entrypoint.sh', import.meta.url)
const entrypointFilePath = fileURLToPath(entrypointPath)
const packageJsonPath = new URL('../package.json', import.meta.url)
const publicBetaSmokeRunnerPath = new URL('./run-public-beta-smoke.sh', import.meta.url)
const publicCapabilityToken = 'A'.repeat(43)
const testHarnessStartupTimeoutMilliseconds = 10_000

// These are source-contract tests: they mirror the full-URI route patterns so
// a regression in the Caddyfile is visible in Node tests. `caddy validate`,
// when available, remains the syntax-level verification of Caddy behavior.
const healthUri = /^\/api\/health$/
const calendarUri = /^\/calendar\/postgres\/[A-Za-z0-9_-]{32,256}\.ics$/

function readCaddyfile() {
  return readFileSync(caddyfilePath, 'utf8')
}

function readDockerfile() {
  return readFileSync(dockerfilePath, 'utf8')
}

function readEntrypoint() {
  return readFileSync(entrypointPath, 'utf8')
}

function readPublicBetaSmokeRunner() {
  return readFileSync(publicBetaSmokeRunnerPath, 'utf8')
}

function writeExecutable(path, source) {
  writeFileSync(path, source)
  chmodSync(path, 0o755)
}

function findBash5Executable() {
  const probe = spawnSync(
    'bash',
    ['-c', 'printf "%s\\n%s" "${BASH_VERSINFO[0]:-0}" "$BASH"'],
    { encoding: 'utf8' },
  )
  if (probe.status !== 0) return null

  const newlineIndex = probe.stdout.indexOf('\n')
  if (newlineIndex === -1) return null
  const majorVersion = Number.parseInt(probe.stdout.slice(0, newlineIndex), 10)
  const executable = probe.stdout.slice(newlineIndex + 1)
  if (!Number.isFinite(majorVersion) || majorVersion < 5 || executable.length === 0) {
    return null
  }
  return executable
}

function waitFor(condition, timeoutMilliseconds, description) {
  return new Promise((resolve, reject) => {
    const deadline = Date.now() + timeoutMilliseconds
    const timer = setInterval(() => {
      if (condition()) {
        clearInterval(timer)
        resolve()
        return
      }
      if (Date.now() >= deadline) {
        clearInterval(timer)
        reject(new Error(`timed out waiting for ${description}`))
      }
    }, 20)
  })
}

function waitForChildExit(child, timeoutMilliseconds) {
  if (child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve({ code: child.exitCode, signal: child.signalCode })
  }
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      cleanup()
      reject(new Error(`entrypoint did not exit within ${timeoutMilliseconds}ms`))
    }, timeoutMilliseconds)
    const onExit = (code, signal) => {
      cleanup()
      resolve({ code, signal })
    }
    const cleanup = () => {
      clearTimeout(timer)
      child.removeListener('exit', onExit)
    }
    child.once('exit', onExit)
  })
}

async function stopTestProcess(child) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return
  child.kill('SIGTERM')
  try {
    await waitForChildExit(child, 2_000)
  } catch {
    child.kill('SIGKILL')
    await waitForChildExit(child, 2_000).catch(() => {})
  }
}

function processGroupIsRunning(processGroupId) {
  try {
    process.kill(-processGroupId, 0)
    return true
  } catch (error) {
    if (error?.code === 'ESRCH') return false
    throw error
  }
}

async function stopTestProcessGroup(child) {
  if (!child?.pid) return

  // `detached: true` makes the spawned entrypoint process the leader of a
  // dedicated group. Its fake Node/Caddy descendants inherit that group, so
  // this cannot address processes outside the test fixture.
  const processGroupId = child.pid
  if (!processGroupIsRunning(processGroupId)) return

  try {
    process.kill(-processGroupId, 'SIGTERM')
  } catch (error) {
    if (error?.code === 'ESRCH') return
    throw error
  }

  try {
    await waitFor(
      () => !processGroupIsRunning(processGroupId),
      2_000,
      `entrypoint test process group ${processGroupId} to stop after SIGTERM`,
    )
  } catch {
    try {
      process.kill(-processGroupId, 'SIGKILL')
    } catch (error) {
      if (error?.code === 'ESRCH') return
      throw error
    }
    await waitFor(
      () => !processGroupIsRunning(processGroupId),
      2_000,
      `entrypoint test process group ${processGroupId} to stop after SIGKILL`,
    ).catch(() => {})
  }
}

test('isolated entrypoint-test process-group cleanup reaps a descendant after its leader exits', async () => {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-entrypoint-cleanup-'))
  const descendantPidPath = join(temporaryDirectory, 'descendant.pid')
  let groupLeader

  try {
    groupLeader = spawn('bash', ['-c', 'sleep 60 & printf "%s" "$!" > "$NP_TEST_DESCENDANT_PID"'], {
      detached: true,
      env: {
        PATH: process.env.PATH,
        NP_TEST_DESCENDANT_PID: descendantPidPath,
      },
      stdio: 'ignore',
    })

    await waitFor(() => existsSync(descendantPidPath), 2_000, 'cleanup-test descendant PID')
    await waitForChildExit(groupLeader, 2_000)

    const descendantPid = Number.parseInt(readFileSync(descendantPidPath, 'utf8'), 10)
    assert.ok(Number.isSafeInteger(descendantPid) && descendantPid > 1, 'fixture must record a live descendant PID')
    assert.doesNotThrow(() => process.kill(descendantPid, 0), 'fixture descendant must outlive its group leader')

    await stopTestProcessGroup(groupLeader)
    await waitFor(
      () => {
        try {
          process.kill(descendantPid, 0)
          return false
        } catch (error) {
          if (error?.code === 'ESRCH') return true
          throw error
        }
      },
      2_000,
      'cleanup-test descendant exit',
    )
  } finally {
    await stopTestProcessGroup(groupLeader)
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})

function countMatches(value, pattern) {
  return (value.match(pattern) ?? []).length
}

function extractBalancedBlock(source, marker) {
  const markerIndex = source.indexOf(marker)
  assert.notEqual(markerIndex, -1, `missing ${marker} handler`)

  const openingBraceIndex = source.indexOf('{', markerIndex + marker.length)
  assert.notEqual(openingBraceIndex, -1, `${marker} must open a block`)

  let depth = 0
  for (let index = openingBraceIndex; index < source.length; index += 1) {
    if (source[index] === '{') depth += 1
    if (source[index] === '}') depth -= 1

    if (depth === 0) return source.slice(markerIndex, index + 1)
  }

  assert.fail(`${marker} block is not balanced`)
}

function assertAllowlistedProxyHandler(handlerBlock, name) {
  const proxyBlock = extractBalancedBlock(handlerBlock, 'reverse_proxy 127.0.0.1:3001')

  assert.equal(countMatches(proxyBlock, /reverse_proxy 127\.0\.0\.1:3001/g), 1, `${name} must proxy once through loopback`)
  assert.equal(countMatches(proxyBlock, /header_up Host 127\.0\.0\.1:3001/g), 1, `${name} must rewrite Host once`)

  for (const header of [
    'Authorization',
    'Cookie',
    'Forwarded',
    'Proxy-Authorization',
    'Referer',
    'X-Forwarded-Host',
  ]) {
    assert.equal(countMatches(proxyBlock, new RegExp(`header_up -${header}`, 'g')), 1, `${name} must strip ${header}`)
  }

  assert.equal(countMatches(proxyBlock, /@upstream_failure status 5xx/g), 1, `${name} must match one upstream 5xx response`)
  assert.equal(countMatches(proxyBlock, /handle_response @upstream_failure/g), 1, `${name} must handle one upstream 5xx response`)

  const upstreamFailureBlock = extractBalancedBlock(proxyBlock, 'handle_response @upstream_failure')
  assert.match(upstreamFailureBlock, /header Cache-Control "no-store"/)
  assert.match(upstreamFailureBlock, /header Content-Type "text\/plain; charset=utf-8"/)
  assert.match(upstreamFailureBlock, /header Retry-After "300"/)
  assert.match(upstreamFailureBlock, /header X-Content-Type-Options "nosniff"/)
  assert.match(upstreamFailureBlock, /respond "temporarily unavailable" 503/)
}

test('public Caddy exposes only the exact health and PostgreSQL calendar capability routes', () => {
  const caddyfile = readCaddyfile()

  assert.ok(caddyfile.includes('vars_regexp {http.request.uri} ^/api/health$'))
  assert.ok(caddyfile.includes('vars_regexp {http.request.uri} ^/calendar/postgres/[A-Za-z0-9_-]{32,256}\\.ics$'))
  assert.match(caddyfile, /@health\s*\{\s*method GET/s)
  assert.match(caddyfile, /@calendar\s*\{\s*method GET HEAD/s)
  assert.doesNotMatch(caddyfile, /@provision|handle @provision/)

  for (const path of [
    '/api/health',
    `/calendar/postgres/${publicCapabilityToken}.ics`,
  ]) {
    const allowed = healthUri.test(path) || calendarUri.test(path)
    assert.equal(allowed, true)
  }

  for (const path of [
    '/api/health?probe=1',
    '/api/health/',
    '/api/subscription-feeds/academic',
    '/api/subscription-feeds/academic?retry=1',
    '/api/subscription-feeds/academic/',
    `/calendar/postgres/${publicCapabilityToken}.ics?token=1`,
    `/calendar/postgres/${publicCapabilityToken}.ics/extra`,
    `/calendar/${publicCapabilityToken}.ics`,
    '/api/academic-direct-feeds/ready',
    '/api/subscription-feeds/academic/activate',
  ]) {
    const allowed = healthUri.test(path) || calendarUri.test(path)
    assert.equal(allowed, false)
  }
})

test('public Caddy uses a public plain-HTTP listener without turning 0.0.0.0 into a Host matcher', () => {
  const caddyfile = readCaddyfile()

  assert.match(caddyfile, /^\s*admin off\s*$/m)
  assert.match(caddyfile, /^\s*auto_https off\s*$/m)
  assert.match(caddyfile, /^http:\/\/:\{\$PORT\}\s*\{$/m)
  assert.match(caddyfile, /^\s*bind 0\.0\.0\.0\s*$/m)
  assert.doesNotMatch(caddyfile, /https:\/\//)
  assert.doesNotMatch(caddyfile, /tls\s+/)
  assert.doesNotMatch(caddyfile, /log(?:\s|$)/m)
})

test('public Caddy independently contains every allowlisted proxy boundary and upstream failure response', () => {
  const caddyfile = readCaddyfile()

  for (const [name, marker] of [
    ['health', 'handle @health'],
    ['calendar', 'handle @calendar'],
  ]) {
    assertAllowlistedProxyHandler(extractBalancedBlock(caddyfile, marker), name)
  }
})

test('public Caddy contract assertions reject a handler that lacks its own upstream failure response', () => {
  const caddyfile = readCaddyfile()
  const healthBlock = extractBalancedBlock(caddyfile, 'handle @health')
  const malformedHealthBlock = healthBlock.replace(
    /\n\s*@upstream_failure status 5xx\n\s*handle_response @upstream_failure \{[\s\S]*?\n\s*\}\n\s*\}/,
    '\n\t\t}',
  )

  assert.throws(
    () => assertAllowlistedProxyHandler(malformedHealthBlock, 'health'),
    /health must match one upstream 5xx response/,
  )
})

test('public Caddy preserves explicit handler precedence before the final closed catch-all', () => {
  const caddyfile = readCaddyfile()
  const handlerIndexes = [
    caddyfile.indexOf('handle @health'),
    caddyfile.indexOf('handle @calendar'),
    caddyfile.indexOf('handle @reserved'),
    caddyfile.indexOf('handle @static'),
    caddyfile.indexOf('\n\thandle {\n'),
  ]

  assert.ok(handlerIndexes.every((index) => index >= 0), 'every public routing handler must be present')
  assert.deepEqual([...handlerIndexes].sort((left, right) => left - right), handlerIndexes)
})

test('public Caddy keeps API and calendar fallbacks closed while serving only safe static methods', () => {
  const caddyfile = readCaddyfile()

  const reservedMatcher = caddyfile.match(/@reserved\s*\{\s*path \/api \/api\/\* \/calendar \/calendar\/\*\s*\}/s)
  const reservedHandler = caddyfile.match(/handle @reserved\s*\{\s*import not_found\s*\}/s)

  assert.ok(reservedMatcher, 'reserved matcher must cover exact API/calendar roots and descendants')
  assert.ok(reservedHandler, 'reserved API/calendar paths must use the closed not-found handler')
  assert.ok(
    reservedHandler.index < caddyfile.indexOf('@static'),
    'reserved API/calendar paths must be handled before the static SPA fallback',
  )
  assert.match(caddyfile, /@static\s*\{\s*method GET HEAD/s)
  assert.match(caddyfile, /root \* \/srv\/noticepilot\/dist/)
  assert.match(caddyfile, /try_files \{path\} \/index\.html/)
  assert.match(caddyfile, /file_server/)
  assert.match(caddyfile, /respond "not found" 404/)
  assert.match(caddyfile, /header Cache-Control "no-store"/)
  assert.match(caddyfile, /handle_errors\s*\{[\s\S]*respond "temporarily unavailable" 503/s)
})

test('the image keeps beta and demo targets separate with isolated dependency installs', () => {
  const dockerfile = readDockerfile()
  const fromLines = dockerfile.match(/^FROM .+$/gm) ?? []

  assert.deepEqual(fromLines, [
    'FROM node:22-bookworm-slim AS frontend-build',
    'FROM node:22-bookworm-slim AS production-dependencies',
    'FROM caddy:2.11.3-alpine AS caddy-binary',
    'FROM node:22-bookworm-slim AS runtime',
    'FROM runtime AS demo',
  ])
  assert.doesNotMatch(dockerfile, /:latest(?:\s|$)/)

  const frontendStage = dockerfile.slice(
    dockerfile.indexOf('FROM node:22-bookworm-slim AS frontend-build'),
    dockerfile.indexOf('FROM node:22-bookworm-slim AS production-dependencies'),
  )
  assert.match(frontendStage, /ARG VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA=false/)
  assert.match(frontendStage, /ENV VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA=\$VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA/)
  assert.match(frontendStage, /RUN npm ci/)
  assert.match(frontendStage, /RUN npm run build/)
  assert.doesNotMatch(frontendStage, /VITE_NOTICEPILOT_CALENDAR_ORIGIN/)

  const productionDependencyStage = dockerfile.slice(
    dockerfile.indexOf('FROM node:22-bookworm-slim AS production-dependencies'),
    dockerfile.indexOf('FROM caddy:2.11.3-alpine AS caddy-binary'),
  )
  assert.match(productionDependencyStage, /RUN npm ci --omit=dev/)
  assert.doesNotMatch(productionDependencyStage, /npm run build/)
})

test('public beta runtime strips the inherited Caddy file capability before non-root execution', () => {
  const dockerfile = readDockerfile()
  const runtimeStage = dockerfile.slice(dockerfile.indexOf('FROM node:22-bookworm-slim AS runtime'))
  const capabilityBearingSourcePath = '/tmp/caddy-with-capability'
  const sourceCopy = `COPY --from=caddy-binary /usr/bin/caddy ${capabilityBearingSourcePath}`
  const sourceRemoval = `rm -f ${capabilityBearingSourcePath}`

  assert.ok(runtimeStage.includes(sourceCopy), 'the capability-bearing Caddy source must first copy to a temporary path')
  assert.match(
    runtimeStage,
    /install --owner=root --group=root --mode=0755 \\\s*\n\s*\/tmp\/caddy-with-capability \/usr\/bin\/caddy/,
    'GNU install must create the final root-owned 0755 Caddy binary',
  )
  assert.ok(runtimeStage.includes(sourceRemoval), 'the temporary capability-bearing Caddy source must be removed')
  assert.doesNotMatch(
    runtimeStage,
    /^COPY --from=caddy-binary \/usr\/bin\/caddy \/usr\/bin\/caddy$/m,
    'the runtime must not directly copy the capability-bearing Caddy source to the final path',
  )
})

test('public beta runtime supplies its versioned Python interpreter before installing requirements and copying its constrained crawler runtime surface', () => {
  const dockerfile = readDockerfile()
  const runtimeStage = dockerfile.slice(dockerfile.indexOf('FROM node:22-bookworm-slim AS runtime'))

  for (const packageName of ['python3', 'python3-venv', 'ca-certificates', 'tini']) {
    assert.match(runtimeStage, new RegExp(`(?:^|\\s)${packageName}(?:\\\\?\\s|$)`))
  }
  const externalPythonCopy = 'COPY --from=python:3.12.12-slim-bookworm /usr/local /usr/local'
  const venvCreation = '/usr/local/bin/python3 -m venv /opt/noticepilot-venv'
  assert.ok(runtimeStage.includes(externalPythonCopy), 'the runtime must copy the versioned external Python interpreter')
  assert.ok(runtimeStage.includes(venvCreation), 'the runtime must create its venv with the versioned external Python interpreter')
  assert.ok(
    runtimeStage.indexOf(externalPythonCopy) < runtimeStage.indexOf(venvCreation),
    'the versioned Python interpreter must be available before the venv is created',
  )
  assert.match(
    runtimeStage,
    /apt-get clean\s*\\\n\s*&& rm -rf \/var\/lib\/apt\/lists\/\*/,
    'the runtime apt install layer must remove package index lists before the layer is committed',
  )
  const requirementsCopy = 'COPY packages/noticepilot-knu-crawler/requirements.txt ./packages/noticepilot-knu-crawler/requirements.txt'
  const venvInstall = '/opt/noticepilot-venv/bin/pip install --no-cache-dir -r packages/noticepilot-knu-crawler/requirements.txt'
  assert.ok(runtimeStage.includes(requirementsCopy), 'the requirements manifest must be copied before Python dependencies are installed')
  assert.ok(runtimeStage.includes(venvInstall), 'the runtime must install the reviewed Python requirements')
  assert.ok(
    runtimeStage.indexOf(requirementsCopy) < runtimeStage.indexOf(venvInstall),
    'Python requirements must be available before the venv installation layer',
  )
  assert.match(runtimeStage, /ENV PYTHONDONTWRITEBYTECODE=1/)
  assert.match(runtimeStage, /ENV PYTHONUNBUFFERED=1/)
  assert.match(runtimeStage, /ENV PATH="\/opt\/noticepilot-venv\/bin:\$PATH"/)

  for (const requiredCopy of [
    'COPY --from=frontend-build /app/dist ./dist',
    'COPY --from=production-dependencies /app/node_modules ./node_modules',
    'COPY package.json ./package.json',
    'COPY server ./server',
    'COPY packages/noticepilot-knu-crawler ./packages/noticepilot-knu-crawler',
    'COPY deploy/public ./deploy/public',
    'COPY shared/calendarDiagnostics.js ./shared/calendarDiagnostics.js',
    'COPY shared/publicAcademicBetaPolicy.js ./shared/publicAcademicBetaPolicy.js',
  ]) {
    assert.ok(runtimeStage.includes(requiredCopy), `missing runtime copy: ${requiredCopy}`)
  }

  assert.match(runtimeStage, /groupadd --gid 10001 noticepilot/)
  assert.match(runtimeStage, /useradd --uid 10001 --gid 10001/)
  assert.match(runtimeStage, /ENV XDG_CONFIG_HOME=\/var\/lib\/noticepilot\/caddy\/config/)
  assert.match(runtimeStage, /ENV XDG_DATA_HOME=\/var\/lib\/noticepilot\/caddy\/data/)
  assert.match(runtimeStage, /chown -R noticepilot:noticepilot \/var\/lib\/noticepilot/)
  assert.match(runtimeStage, /^USER noticepilot$/m)
  assert.match(
    runtimeStage,
    /^ENTRYPOINT \["\/usr\/bin\/tini", "--", "\/srv\/noticepilot\/deploy\/public\/entrypoint\.sh"\]$/m,
  )
})

test('public beta Docker context excludes local state without excluding required Python runtime modules', () => {
  const dockerignore = new Set(readFileSync(dockerignorePath, 'utf8').split(/\r?\n/))

  for (const exclusion of [
    '.git',
    'node_modules',
    '.codex',
    '.env*',
    '**/.env*',
    '.noticepilot-local',
    '**/.noticepilot-local',
    '.superpowers',
    'coverage',
    '**/__pycache__',
    '**/*.pyc',
    '**/*.pyo',
    '**/*.db',
    '**/*.sqlite',
    '**/*.sqlite3',
    '**/*.capability',
  ]) {
    assert.ok(dockerignore.has(exclusion), `missing Docker context exclusion: ${exclusion}`)
  }
  assert.equal(dockerignore.has('packages/noticepilot-knu-crawler'), false)
  assert.equal(dockerignore.has('*.py'), false)
  assert.ok(dockerignore.has('**/academic_parent_schedules'))
})

test('public beta Docker context excludes crawler operational evidence while retaining required runtime modules and deterministic seed inputs', () => {
  const dockerignore = new Set(readFileSync(dockerignorePath, 'utf8').split(/\r?\n/))

  for (const exclusion of [
    'packages/noticepilot-knu-crawler/baseline',
    'packages/noticepilot-knu-crawler/derived',
    'packages/noticepilot-knu-crawler/projection',
    'packages/noticepilot-knu-crawler/registry',
    'packages/noticepilot-knu-crawler/runtime/*',
    'packages/noticepilot-knu-crawler/tests',
    'packages/noticepilot-knu-crawler/tools',
    'packages/noticepilot-knu-crawler/samples',
    'packages/noticepilot-knu-crawler/sample_reports',
    'packages/noticepilot-knu-crawler/snapshots',
  ]) {
    assert.ok(dockerignore.has(exclusion), `missing crawler operational-evidence exclusion: ${exclusion}`)
  }

  for (const inclusion of [
    '!packages/noticepilot-knu-crawler/runtime/*.py',
  ]) {
    assert.ok(dockerignore.has(inclusion), `missing required runtime inclusion: ${inclusion}`)
  }

  for (const requiredSeedInput of [
    'packages/noticepilot-knu-crawler/migrations/postgresql/0009_academic_qrs_direct_feed_integration.sql',
    'packages/noticepilot-knu-crawler/configs/academic_live_source_registry.v0.1.json',
    'packages/noticepilot-knu-crawler/configs/academic_term_bundle_policy.v0.1.json',
  ]) {
    assert.equal(dockerignore.has(requiredSeedInput), false, `required seed input must remain in the Docker context: ${requiredSeedInput}`)
  }
})

test('public beta package scripts preserve the focused contract and smoke commands exactly', () => {
  const packageJson = JSON.parse(readFileSync(packageJsonPath, 'utf8'))

  assert.equal(
    packageJson.scripts['test:public-beta'],
    'node --test shared/publicAcademicBetaPolicy.test.js server/src/services/__tests__/publicAcademicProvisionLimiter.test.js server/src/__tests__/academicRuntimeDirectFeedProvisionRoutes.test.js scripts/publicBetaDeploymentContract.test.js',
  )
  assert.equal(packageJson.scripts['smoke:public-beta'], 'node scripts/environment-dependent-docker-verification.mjs')
  assert.equal(packageJson.scripts['smoke:public-beta:raw'], 'bash scripts/run-public-beta-smoke.sh')
})

test('public beta smoke runner forwards signals to tracked children and bounds resource teardown', () => {
  const runner = readPublicBetaSmokeRunner()
  const privateStateFinalizerIndex = runner.indexOf('remove_private_state()')
  const privateFileRemovalIndex = runner.indexOf('rm -f "$CAPABILITY_STATE_PATH" "$ENV_FILE"', privateStateFinalizerIndex)

  assert.match(runner, /ACTIVE_CHILD_PID=''/)
  assert.match(runner, /run_tracked_command\(\)/)
  assert.match(runner, /run_bounded_command\(\)/)
  assert.match(runner, /kill "-\$signal" "\$ACTIVE_CHILD_PID"/)
  assert.match(runner, /trap 'handle_signal INT 130' SIGINT/)
  assert.match(runner, /trap 'handle_signal TERM 143' SIGTERM/)
  assert.match(runner, /trap 'remove_private_state' SIGINT SIGTERM/)
  assert.match(runner, /run_compose_bounded "\$COMPOSE_CLEANUP_TIMEOUT_SECONDS"/)
  assert.ok(privateFileRemovalIndex > privateStateFinalizerIndex, 'the idempotent finalizer must remove private files')
  assert.match(runner, /cleanup\(\)[\s\S]*?remove_private_state/)
  assert.match(runner, /handle_signal\(\)[\s\S]*?cleanup[\s\S]*?remove_private_state[\s\S]*?exit "\$exit_status"/)
  assert.match(runner, /run_compose_bounded "\$COMPOSE_CONFIG_TIMEOUT_SECONDS" config --quiet/)
  assert.match(runner, /run_compose_bounded "\$COMPOSE_BUILD_TIMEOUT_SECONDS" build/)
  assert.match(runner, /run_compose_bounded "\$COMPOSE_STARTUP_TIMEOUT_SECONDS" up --detach --no-build/)
  assert.match(runner, /down -v --rmi local --remove-orphans/)
  assert.match(runner, /run_tracked_command env[\s\S]*?node scripts\/public-beta-smoke\.mjs/)
})

test('public beta smoke runner promptly forwards TERM, tears down, and removes private runtime state without live Docker', async () => {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-smoke-signal-'))
  const fakeBin = join(temporaryDirectory, 'bin')
  const runtimeParent = join(temporaryDirectory, 'runtime')
  const eventLog = join(temporaryDirectory, 'events.log')
  const startupMarker = join(temporaryDirectory, 'startup.marker')
  let runnerChild

  try {
    mkdirSync(fakeBin)
    mkdirSync(runtimeParent)
    writeExecutable(join(fakeBin, 'docker'), `#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "$NP_SMOKE_EVENT_LOG"
if [[ "$*" == 'compose version' ]]; then
  exit 0
fi
if [[ " $* " == *' config --quiet '* || " $* " == *' build '* ]]; then
  exit 0
fi
if [[ " $* " == *' up --detach --no-build '* ]]; then
  : > "$NP_SMOKE_STARTUP_MARKER"
  trap 'printf "%s\\n" "startup-term" >> "$NP_SMOKE_EVENT_LOG"; exit 143' TERM
  while true; do sleep 0.1; done
fi
if [[ " $* " == *' down -v --rmi local --remove-orphans '* ]]; then
  printf '%s\\n' 'down-complete' >> "$NP_SMOKE_EVENT_LOG"
  exit 0
fi
if [[ "\${1:-}" == 'ps' || "\${1:-}" == 'volume' || "\${1:-}" == 'network' || "\${1:-}" == 'image' ]]; then
  exit 0
fi
exit 1
`)

    runnerChild = spawn('bash', [fileURLToPath(publicBetaSmokeRunnerPath)], {
      cwd: fileURLToPath(new URL('..', import.meta.url)),
      detached: true,
      env: {
        ...process.env,
        PATH: `${fakeBin}${delimiter}${process.env.PATH}`,
        TMPDIR: runtimeParent,
        NP_SMOKE_EVENT_LOG: eventLog,
        NP_SMOKE_STARTUP_MARKER: startupMarker,
      },
      stdio: 'ignore',
    })

    await waitFor(
      () => existsSync(startupMarker),
      testHarnessStartupTimeoutMilliseconds,
      'fake Compose startup',
    )
    runnerChild.kill('SIGTERM')
    const exit = await waitForChildExit(runnerChild, 5_000)

    assert.equal(exit.code, 143)
    const events = readFileSync(eventLog, 'utf8')
    assert.match(events, /startup-term/)
    assert.match(events, /down -v --rmi local --remove-orphans/)
    assert.match(events, /down-complete/)
    assert.deepEqual(readdirSync(runtimeParent), [], 'private smoke runtime directory must be removed')
  } finally {
    if (runnerChild && runnerChild.exitCode === null && runnerChild.signalCode === null) {
      await stopTestProcessGroup(runnerChild)
    }
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})

test('public beta smoke runner removes private state after a bounded hung teardown without live Docker', async () => {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-smoke-timeout-'))
  const fakeBin = join(temporaryDirectory, 'bin')
  const runtimeParent = join(temporaryDirectory, 'runtime')
  const eventLog = join(temporaryDirectory, 'events.log')
  const testRunner = join(temporaryDirectory, 'run-public-beta-smoke.sh')
  let runnerChild

  try {
    mkdirSync(fakeBin)
    mkdirSync(runtimeParent)
    writeExecutable(
      testRunner,
      readPublicBetaSmokeRunner().replace(
        'readonly COMPOSE_CLEANUP_TIMEOUT_SECONDS=30',
        'readonly COMPOSE_CLEANUP_TIMEOUT_SECONDS=1',
      ),
    )
    writeExecutable(join(fakeBin, 'docker'), `#!/usr/bin/env bash
set -euo pipefail
if [[ "$*" == 'compose version' ]]; then
  exit 0
fi
if [[ " $* " == *' config --quiet '* || " $* " == *' build '* ]]; then
  exit 0
fi
if [[ " $* " == *' up --detach --no-build '* ]]; then
  exit 1
fi
if [[ " $* " == *' down -v --rmi local --remove-orphans '* ]]; then
  printf '%s\\n' 'down-started' >> "$NP_SMOKE_EVENT_LOG"
  trap '' TERM
  while true; do sleep 0.1; done
fi
exit 1
`)

    runnerChild = spawn('bash', [testRunner], {
      detached: true,
      env: {
        ...process.env,
        PATH: `${fakeBin}${delimiter}${process.env.PATH}`,
        TMPDIR: runtimeParent,
        NP_SMOKE_EVENT_LOG: eventLog,
      },
      stdio: 'ignore',
    })

    const exit = await waitForChildExit(runnerChild, 6_000)
    assert.notEqual(exit.code, 0)
    assert.match(readFileSync(eventLog, 'utf8'), /down-started/)
    assert.deepEqual(readdirSync(runtimeParent), [], 'private smoke runtime directory must be removed after teardown timeout')
  } finally {
    if (runnerChild && runnerChild.exitCode === null && runnerChild.signalCode === null) {
      await stopTestProcessGroup(runnerChild)
    }
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})

test('public beta smoke runner removes private state when TERM interrupts active teardown without live Docker', async () => {
  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-smoke-cleanup-signal-'))
  const fakeBin = join(temporaryDirectory, 'bin')
  const runtimeParent = join(temporaryDirectory, 'runtime')
  const teardownMarker = join(temporaryDirectory, 'teardown.marker')
  const testRunner = join(temporaryDirectory, 'run-public-beta-smoke.sh')
  let runnerChild

  try {
    mkdirSync(fakeBin)
    mkdirSync(runtimeParent)
    writeExecutable(join(fakeBin, 'docker'), `#!/usr/bin/env bash
set -euo pipefail
if [[ "$*" == 'compose version' ]]; then
  exit 0
fi
if [[ " $* " == *' config --quiet '* || " $* " == *' build '* ]]; then
  exit 0
fi
if [[ " $* " == *' up --detach --no-build '* ]]; then
  exit 1
fi
if [[ " $* " == *' down -v --rmi local --remove-orphans '* ]]; then
  : > "$NP_SMOKE_TEARDOWN_MARKER"
  trap 'exit 143' TERM
  while true; do sleep 0.1; done
fi
if [[ "\${1:-}" == 'ps' || "\${1:-}" == 'volume' || "\${1:-}" == 'network' || "\${1:-}" == 'image' ]]; then
  exit 0
fi
exit 1
`)
    writeExecutable(testRunner, readPublicBetaSmokeRunner())

    runnerChild = spawn('bash', [testRunner], {
      detached: true,
      env: {
        ...process.env,
        PATH: `${fakeBin}${delimiter}${process.env.PATH}`,
        TMPDIR: runtimeParent,
        NP_SMOKE_TEARDOWN_MARKER: teardownMarker,
      },
      stdio: 'ignore',
    })

    await waitFor(() => existsSync(teardownMarker), 2_000, 'fake Compose teardown')
    runnerChild.kill('SIGTERM')
    const exit = await waitForChildExit(runnerChild, 5_000)

    assert.equal(exit.code, 143)
    assert.deepEqual(readdirSync(runtimeParent), [], 'private smoke runtime directory must be removed after teardown signal')
  } finally {
    if (runnerChild && runnerChild.exitCode === null && runnerChild.signalCode === null) {
      await stopTestProcessGroup(runnerChild)
    }
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})

test('public beta entrypoint is valid Bash and rejects unsafe environment without disclosing the database URL', () => {
  const syntax = spawnSync('bash', ['-n', entrypointFilePath], { encoding: 'utf8' })
  assert.equal(syntax.status, 0, syntax.stderr)

  const secret = 'postgresql://sentinel-user:sentinel-password@db/noticepilot'
  const cases = [
    {},
    { PORT: '' },
    { PORT: '  ' },
    { PORT: 'abc' },
    { PORT: '0' },
    { PORT: '65536' },
    { PORT: '3001' },
    { PORT: '8080' },
    { PORT: '8080', NOTICEPILOT_ACADEMIC_DATABASE_URL: '' },
    { PORT: '8080', NOTICEPILOT_ACADEMIC_DATABASE_URL: ' \t ' },
  ]

  for (const overrides of cases) {
    const environment = {
      PATH: process.env.PATH,
      NOTICEPILOT_ACADEMIC_DATABASE_URL: secret,
      ...overrides,
    }
    if (!Object.hasOwn(overrides, 'PORT')) delete environment.PORT
    if (Object.hasOwn(overrides, 'PORT') && overrides.PORT === '8080' && !Object.hasOwn(overrides, 'NOTICEPILOT_ACADEMIC_DATABASE_URL')) {
      delete environment.NOTICEPILOT_ACADEMIC_DATABASE_URL
    }

    const result = spawnSync('bash', [entrypointFilePath], {
      cwd: new URL('..', import.meta.url),
      encoding: 'utf8',
      env: environment,
    })
    assert.notEqual(result.status, 0, `invalid environment unexpectedly passed: ${JSON.stringify(overrides)}`)
    assert.equal(result.stderr.trim(), 'NoticePilot startup configuration is invalid.')
    assert.doesNotMatch(`${result.stdout}\n${result.stderr}`, /sentinel-user|sentinel-password/)
  }
})

test('public beta entrypoint source contract preserves startup order, isolated child configuration, and supervision', () => {
  const entrypoint = readEntrypoint()
  const orderMarkers = [
    'PUBLIC_PORT="$PORT"',
    'server/python/public_academic_beta_bootstrap.py',
    'exec node server/src/index.js',
    'http://127.0.0.1:3001/api/health',
    'exec caddy run --config deploy/public/Caddyfile --adapter caddyfile',
  ]
  const markerIndexes = orderMarkers.map((marker) => entrypoint.indexOf(marker))

  assert.ok(markerIndexes.every((index) => index >= 0), 'all startup phases must be present')
  assert.deepEqual([...markerIndexes].sort((left, right) => left - right), markerIndexes)
  assert.doesNotMatch(entrypoint, /set -x/)

  for (const assignment of [
    'HOST=127.0.0.1',
    'PORT=3001',
    'NOTICEPILOT_API_PORT=3001',
    'NOTICEPILOT_ENABLE_REFERENCE_FEED=false',
    'NOTICEPILOT_ENABLE_SLITE_FEED=false',
    'NOTICEPILOT_ENABLE_ACADEMIC_RUNTIME=false',
    'NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED=true',
    'NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED_PROVISIONING=false',
    'NOTICEPILOT_PUBLIC_ACADEMIC_BETA=true',
    'NODE_ENV=production',
  ]) {
    assert.match(entrypoint, new RegExp(`export ${assignment}`))
  }
  assert.match(entrypoint, /unset NOTICEPILOT_ACADEMIC_DATABASE_URL/)
  assert.match(entrypoint, /trap ['"]handle_signal TERM['"] SIGTERM/)
  assert.match(entrypoint, /trap ['"]handle_signal INT['"] SIGINT/)
  assert.match(entrypoint, /for _attempt in \$\(seq 1 60\)/)
  assert.match(entrypoint, /AbortSignal\.timeout\(500\)/)
  assert.match(entrypoint, /response\.status !== 200/)
  assert.match(entrypoint, /body\?\.status !== "ok"/)
  assert.match(entrypoint, /wait -n/)
})

test('public beta entrypoint tracks bootstrap as a child and exits before starting Node or Caddy after shutdown is requested', () => {
  const entrypoint = readEntrypoint()

  assert.match(entrypoint, /BOOTSTRAP_PID=''/)
  assert.match(entrypoint, /python3 -B server\/python\/public_academic_beta_bootstrap\.py &/)
  assert.match(entrypoint, /terminate_child "\$signal" "\$BOOTSTRAP_PID"/)
  assert.match(entrypoint, /if \[\[ "\$RECEIVED_SIGNAL" == 'INT' \]\]; then[\s\S]*?exit 130/)
  assert.match(entrypoint, /if \[\[ "\$RECEIVED_SIGNAL" == 'TERM' \]\]; then[\s\S]*?exit 143/)

  const bootstrapIndex = entrypoint.indexOf('python3 -B server/python/public_academic_beta_bootstrap.py &')
  const nodeIndex = entrypoint.indexOf('exec node server/src/index.js')
  const caddyIndex = entrypoint.indexOf('exec caddy run --config deploy/public/Caddyfile --adapter caddyfile')
  const bootstrapWaitIndex = entrypoint.indexOf('if wait "$BOOTSTRAP_PID"', bootstrapIndex)
  const terminationGateIndex = entrypoint.indexOf('exit_for_signal', bootstrapWaitIndex)
  assert.ok(bootstrapWaitIndex > bootstrapIndex, 'the startup script must wait for the tracked bootstrap child')
  assert.ok(terminationGateIndex > bootstrapIndex, 'the bootstrap wait must check for shutdown before Node starts')
  assert.ok(terminationGateIndex < nodeIndex, 'Node must not start after a shutdown request during bootstrap')
  assert.ok(terminationGateIndex < caddyIndex, 'Caddy must not start after a shutdown request during bootstrap')
})

test('public beta entrypoint forwards shutdown to bootstrap and does not start serving children when Bash 5 is available', async (t) => {
  const bashExecutable = findBash5Executable()
  if (!bashExecutable) {
    t.skip('Bash 5 wait -n is unavailable')
    return
  }

  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-entrypoint-signal-'))
  const fakeBin = join(temporaryDirectory, 'bin')
  const logPath = join(temporaryDirectory, 'events.log')
  const bootstrapPidPath = join(temporaryDirectory, 'bootstrap.pid')
  let entrypointChild

  try {
    mkdirSync(fakeBin)
    writeExecutable(join(fakeBin, 'python3'), `#!/usr/bin/env bash
printf '%s\\n' "$$" > "$NP_TEST_BOOTSTRAP_PID"
printf 'bootstrap-start\\n' >> "$NP_TEST_LOG"
trap 'printf "bootstrap-term\\n" >> "$NP_TEST_LOG"; exit 0' TERM INT
while true; do sleep 1; done
`)
    writeExecutable(join(fakeBin, 'node'), `#!/usr/bin/env bash
if [[ "\${1-}" == '-e' ]]; then
  exit 1
fi
printf 'node-start\\n' >> "$NP_TEST_LOG"
trap 'exit 0' TERM INT
while true; do sleep 1; done
`)
    writeExecutable(join(fakeBin, 'caddy'), `#!/usr/bin/env bash
printf 'caddy-start\\n' >> "$NP_TEST_LOG"
trap 'exit 0' TERM INT
while true; do sleep 1; done
`)

    entrypointChild = spawn(bashExecutable, [entrypointFilePath], {
      cwd: new URL('..', import.meta.url),
      env: {
        PATH: `${fakeBin}${delimiter}/usr/bin:/bin`,
        PORT: '8080',
        NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://sentinel-user:sentinel-password@db/noticepilot',
        NP_TEST_LOG: logPath,
        NP_TEST_BOOTSTRAP_PID: bootstrapPidPath,
      },
      stdio: 'ignore',
    })

    await waitFor(
      () => existsSync(logPath) && readFileSync(logPath, 'utf8').includes('bootstrap-start'),
      2_000,
      'bootstrap start',
    )
    entrypointChild.kill('SIGTERM')
    const exit = await waitForChildExit(entrypointChild, 5_000)
    assert.equal(exit.signal, null)
    assert.equal(exit.code, 143)

    const events = readFileSync(logPath, 'utf8').trim().split('\n')
    assert.ok(events.includes('bootstrap-term'), `bootstrap must receive shutdown: ${JSON.stringify(events)}`)
    assert.equal(events.includes('node-start'), false, `Node must not start after bootstrap shutdown: ${JSON.stringify(events)}`)
    assert.equal(events.includes('caddy-start'), false, `Caddy must not start after bootstrap shutdown: ${JSON.stringify(events)}`)
  } finally {
    await stopTestProcess(entrypointChild)
    if (existsSync(bootstrapPidPath)) {
      const bootstrapPid = Number.parseInt(readFileSync(bootstrapPidPath, 'utf8'), 10)
      if (Number.isSafeInteger(bootstrapPid) && bootstrapPid > 1) {
        try {
          process.kill(bootstrapPid, 'SIGTERM')
        } catch (error) {
          if (error?.code !== 'ESRCH') throw error
        }
      }
    }
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})

test('public beta entrypoint uses Caddy-first exit to terminate Node when Bash 5 wait -n is available', async (t) => {
  const bashExecutable = findBash5Executable()
  if (!bashExecutable) {
    t.skip('Bash 5 wait -n is unavailable')
    return
  }

  const temporaryDirectory = mkdtempSync(join(tmpdir(), 'noticepilot-entrypoint-'))
  const fakeBin = join(temporaryDirectory, 'bin')
  const logPath = join(temporaryDirectory, 'events.log')
  const realNode = process.execPath
  let entrypointChild
  let stdout = ''
  let stderr = ''

  try {
    mkdirSync(fakeBin)
    writeExecutable(join(fakeBin, 'python3'), `#!/usr/bin/env bash
printf 'bootstrap:%s:%s\\n' "$1" "$2" >> "$NP_TEST_LOG"
exit 0
`)
    writeExecutable(join(fakeBin, 'node'), `#!/usr/bin/env bash
if [[ "\${1-}" == "-e" ]]; then
  exec "$REAL_NODE" "$@"
fi
printf 'node:%s:%s:%s:%s:%s:%s:%s:%s:%s:%s:%s\\n' "$HOST" "$PORT" "$NOTICEPILOT_API_PORT" "$NOTICEPILOT_ENABLE_REFERENCE_FEED" "$NOTICEPILOT_ENABLE_SLITE_FEED" "$NOTICEPILOT_ENABLE_ACADEMIC_RUNTIME" "$NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED" "$NOTICEPILOT_ENABLE_ACADEMIC_DIRECT_FEED_PROVISIONING" "$NOTICEPILOT_PUBLIC_ACADEMIC_BETA" "$NODE_ENV" "\${NOTICEPILOT_ACADEMIC_DATABASE_URL+set}" >> "$NP_TEST_LOG"
exec "$REAL_NODE" -e '
  const fs = require("node:fs");
  const http = require("node:http");
  const server = http.createServer((_request, response) => {
    response.writeHead(200, {"content-type": "application/json"});
    response.end(JSON.stringify({status: "ok"}));
  });
  const stop = () => {
    fs.appendFileSync(process.env.NP_TEST_LOG, "node-term\\n");
    server.close(() => process.exit(0));
  };
  process.on("SIGTERM", stop);
  process.on("SIGINT", stop);
  server.listen(3001, "127.0.0.1");
'
`)
    writeExecutable(join(fakeBin, 'caddy'), `#!/usr/bin/env bash
printf 'caddy:%s:%s:%s\\n' "$PORT" "\${NOTICEPILOT_ACADEMIC_DATABASE_URL+set}" "$*" >> "$NP_TEST_LOG"
exit 7
`)

    entrypointChild = spawn(bashExecutable, [entrypointFilePath], {
      cwd: new URL('..', import.meta.url),
      detached: true,
      env: {
        PATH: `${fakeBin}${delimiter}/usr/bin:/bin`,
        PORT: '8080',
        NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://sentinel-user:sentinel-password@db/noticepilot',
        NP_TEST_LOG: logPath,
        REAL_NODE: realNode,
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    entrypointChild.stdout.setEncoding('utf8')
    entrypointChild.stderr.setEncoding('utf8')
    entrypointChild.stdout.on('data', (chunk) => { stdout += chunk })
    entrypointChild.stderr.on('data', (chunk) => { stderr += chunk })
    const exit = await waitForChildExit(entrypointChild, 10_000)
    assert.notEqual(exit.code, 0)
    assert.equal(exit.signal, null, `entrypoint timed out: ${stderr}`)
    assert.doesNotMatch(`${stdout}\n${stderr}`, /sentinel-user|sentinel-password/)

    const events = readFileSync(logPath, 'utf8').trim().split('\n')
    assert.match(events[0], /^bootstrap:-B:server\/python\/public_academic_beta_bootstrap\.py$/)
    assert.equal(events[1], 'node:127.0.0.1:3001:3001:false:false:false:true:false:true:production:set')
    assert.ok(
      events.includes('caddy:8080::run --config deploy/public/Caddyfile --adapter caddyfile'),
      `Caddy must receive only the public port: ${JSON.stringify(events)}`,
    )
    assert.ok(events.includes('node-term'), 'remaining Node child must receive termination')
  } finally {
    await stopTestProcessGroup(entrypointChild)
    rmSync(temporaryDirectory, { recursive: true, force: true })
  }
})
