import { lstatSync, readFileSync, readdirSync, realpathSync, renameSync, rmSync, rmdirSync, writeFileSync } from 'node:fs'
import { basename, dirname, isAbsolute, normalize } from 'node:path'

const REQUEST_TIMEOUT_MS = 15_000
const HEALTH_DEADLINE_MS = 240_000
const HEALTH_POLL_INTERVAL_MS = 2_000

function failConfiguration() {
  throw new Error('render public beta smoke configuration is invalid')
}

function failAssertion() {
  throw new Error('render public beta smoke assertion failed')
}

function requireCondition(condition) {
  if (!condition) failAssertion()
}

function requireSafeAbsolutePath(value) {
  if (typeof value !== 'string' || !isAbsolute(value)) failConfiguration()
  const parts = value.split('/').slice(1)
  if (parts.some((part) => part === '.' || part === '..')) failConfiguration()
  const normalizedPath = normalize(value).replace(/\/+$/, '')
  if (normalizedPath === '') failConfiguration()
  return normalizedPath
}

function currentUid() {
  if (typeof process.getuid !== 'function') failConfiguration()
  return process.getuid()
}

function lstatRequired(path) {
  try {
    return lstatSync(path)
  } catch {
    failConfiguration()
  }
}

function realpathRequired(path) {
  try {
    return realpathSync(path)
  } catch {
    failConfiguration()
  }
}

function isTrustedMacOsSystemAlias(path, canonicalPath) {
  if (process.platform !== 'darwin') return false
  const rootAlias = ['/var', '/tmp'].find((root) => path === root || path.startsWith(`${root}/`))
  if (rootAlias === undefined) return false
  const rootEntry = lstatRequired(rootAlias)
  if (!rootEntry.isSymbolicLink() || rootEntry.uid !== 0) return false
  const canonicalRoot = realpathRequired(rootAlias)
  return canonicalPath === `${canonicalRoot}${path.slice(rootAlias.length)}`
}

function requireCanonicalPath(value) {
  const path = requireSafeAbsolutePath(value)
  const canonicalPath = realpathRequired(path)
  if (canonicalPath !== path && !isTrustedMacOsSystemAlias(path, canonicalPath)) failConfiguration()
  return canonicalPath
}

function requireOwnedPrivateDirectory(runtimeDirectory) {
  const entry = lstatRequired(runtimeDirectory)
  if (!entry.isDirectory() || entry.isSymbolicLink() || entry.uid !== currentUid() || (entry.mode & 0o777) !== 0o700) failConfiguration()
  if (!/^noticepilot-render-s5\.[A-Za-z0-9]{6,}$/.test(basename(runtimeDirectory))) failConfiguration()
  return runtimeDirectory
}

function requireOwnedPrivateFile(path, { optional = false, empty = false } = {}) {
  let entry
  try {
    entry = lstatSync(path)
  } catch {
    if (optional) return false
    failConfiguration()
  }
  if (!entry.isFile() || entry.isSymbolicLink() || entry.uid !== currentUid() || entry.nlink !== 1 || (entry.mode & 0o777) !== 0o600 || (empty && entry.size !== 0)) failConfiguration()
  return true
}

function validateRuntimeResources(runtimeDirectory, capabilityStatePath) {
  const inputDirectory = requireSafeAbsolutePath(runtimeDirectory)
  const inputState = requireSafeAbsolutePath(capabilityStatePath)
  if (dirname(inputState) !== inputDirectory || basename(inputState) !== 'capabilities.json') failConfiguration()
  const directory = requireCanonicalPath(inputDirectory)
  const state = requireCanonicalPath(inputState)
  if (dirname(state) !== directory || basename(state) !== 'capabilities.json') failConfiguration()
  requireOwnedPrivateDirectory(directory)
  requireOwnedPrivateFile(state)
  const temporaryState = `${directory}/.capabilities.json.tmp`
  requireOwnedPrivateFile(temporaryState, { optional: true })
  return { directory, state, temporaryState }
}

export function validateRenderPublicBetaOrigin(value) {
  try {
    const url = new URL(value)
    if (
      url.protocol !== 'https:' ||
      !url.hostname.endsWith('.onrender.com') ||
      url.pathname !== '/' ||
      url.search !== '' ||
      url.hash !== '' ||
      url.username !== '' ||
      url.password !== '' ||
      !['', '443'].includes(url.port)
    ) failConfiguration()
    return url.origin
  } catch {
    failConfiguration()
  }
}

async function fetchBounded(fetchImpl, url, options = {}, timeoutMs = REQUEST_TIMEOUT_MS, abortSignalTimeout = AbortSignal.timeout) {
  try {
    return await fetchImpl(url, { ...options, redirect: 'manual', signal: abortSignalTimeout(timeoutMs) })
  } catch {
    failAssertion()
  }
}

async function requireStatus(fetchImpl, url, status, options) {
  const response = await fetchBounded(fetchImpl, url, options)
  requireCondition(response.status === status)
  return response
}

async function requirePublicHealth(baseOrigin, fetchImpl, { now, sleep, abortSignalTimeout }) {
  const deadline = now() + HEALTH_DEADLINE_MS
  while (true) {
    const remainingBeforeRequest = deadline - now()
    if (remainingBeforeRequest <= 0) break
    try {
      const response = await fetchBounded(
        fetchImpl,
        new URL('/api/health', baseOrigin).href,
        {},
        Math.min(REQUEST_TIMEOUT_MS, remainingBeforeRequest),
        abortSignalTimeout,
      )
      if (response.status === 200) return
    } catch {
      // Cold Render instances can be unavailable while starting.
    }
    const remainingBeforeSleep = deadline - now()
    if (remainingBeforeSleep <= 0) break
    await sleep(Math.min(HEALTH_POLL_INTERVAL_MS, remainingBeforeSleep))
  }
  failAssertion()
}

async function requirePublicSurface(baseOrigin, fetchImpl, options) {
  await requirePublicHealth(baseOrigin, fetchImpl, options)
  const root = await requireStatus(fetchImpl, new URL('/', baseOrigin).href, 200)
  const html = await root.text()
  const assetMatch = /(?:src|href)=["'](\/assets\/[^"'?]+\.js)["']/.exec(html)
  requireCondition(assetMatch !== null)
  const asset = await requireStatus(fetchImpl, new URL(assetMatch[1], baseOrigin).href, 200)
  requireCondition((await asset.text()).includes('Public Beta'))
  await requireStatus(fetchImpl, new URL('/api/health', baseOrigin).href, 200)
}

async function requireBoundaries(baseOrigin, fetchImpl) {
  for (const [path, options] of [
    ['/api/internal/academic-events/ready', undefined],
    ['/api/internal/academic-events/activate', { method: 'POST' }],
    ['/api/subscription-feeds/academic', undefined],
    ['/api/subscription-feeds/academic', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: '{}',
    }],
    ['/api/subscription-feeds/academic?retry=1', { method: 'POST' }],
    ['/api/subscription-feeds/academic/', { method: 'POST' }],
    ['/calendar/postgres/invalid.ics', undefined],
    ['/calendar/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA.ics', undefined],
  ]) {
    await requireStatus(fetchImpl, new URL(path, baseOrigin).href, 404, options)
  }
}

function writeState(paths, state) {
  paths = validateRuntimeResources(paths.directory, paths.state)
  try {
    requireOwnedPrivateFile(paths.state, { empty: true })
    if (requireOwnedPrivateFile(paths.temporaryState, { optional: true })) rmSync(paths.temporaryState)
    writeFileSync(paths.temporaryState, JSON.stringify(state), { encoding: 'utf8', mode: 0o600, flag: 'wx' })
    requireOwnedPrivateFile(paths.temporaryState)
    renameSync(paths.temporaryState, paths.state)
    requireOwnedPrivateFile(paths.state)
  } catch {
    failAssertion()
  }
}

function validateState(value) {
  if (
    value === null || typeof value !== 'object' || Array.isArray(value) ||
    Object.keys(value).length !== 1 ||
    typeof value.baseOrigin !== 'string'
  ) failConfiguration()
  const baseOrigin = validateRenderPublicBetaOrigin(value.baseOrigin)
  return { baseOrigin }
}

function readState(paths) {
  paths = validateRuntimeResources(paths.directory, paths.state)
  let value
  try {
    value = JSON.parse(readFileSync(paths.state, 'utf8'))
  } catch {
    failConfiguration()
  }
  return validateState(value)
}

async function setup({ paths, baseOrigin, fetchImpl, now, sleep, abortSignalTimeout }) {
  requireOwnedPrivateFile(paths.state, { empty: true })
  const validatedBaseOrigin = validateRenderPublicBetaOrigin(baseOrigin)
  await requirePublicSurface(validatedBaseOrigin, fetchImpl, { now, sleep, abortSignalTimeout })
  await requireBoundaries(validatedBaseOrigin, fetchImpl)
  const state = validateState({ baseOrigin: validatedBaseOrigin })
  writeState(paths, state)
}

async function verifyRestart({ paths, fetchImpl, now, sleep, abortSignalTimeout }) {
  const state = readState(paths)
  await requirePublicSurface(state.baseOrigin, fetchImpl, { now, sleep, abortSignalTimeout })
  await requireBoundaries(state.baseOrigin, fetchImpl)
}

function cleanup({ paths }) {
  paths = validateRuntimeResources(paths.directory, paths.state)
  try {
    requireOwnedPrivateFile(paths.state)
    const hasTemporaryState = requireOwnedPrivateFile(paths.temporaryState, { optional: true })
    rmSync(paths.state)
    if (hasTemporaryState) rmSync(paths.temporaryState)
    if (readdirSync(paths.directory).length === 0) rmdirSync(paths.directory)
  } catch {
    throw new Error('render public beta smoke cleanup failed')
  }
}

export async function runRenderPublicBetaSmoke({
  mode,
  runtimeDirectory,
  capabilityStatePath,
  baseOrigin,
  fetchImpl = fetch,
  now = Date.now,
  sleep = (milliseconds) => new Promise((resolveSleep) => setTimeout(resolveSleep, milliseconds)),
  abortSignalTimeout = AbortSignal.timeout,
  writeStdout = (value) => process.stdout.write(value),
} = {}) {
  if (!['setup', 'verify-restart', 'cleanup'].includes(mode)) failConfiguration()
  const paths = validateRuntimeResources(runtimeDirectory, capabilityStatePath)
  const parameters = { paths, baseOrigin, fetchImpl, now, sleep, abortSignalTimeout }
  if (mode === 'setup') await setup(parameters)
  if (mode === 'verify-restart') await verifyRestart(parameters)
  if (mode === 'cleanup') cleanup(parameters)
  writeStdout(`render_public_beta_${mode === 'verify-restart' ? 'restart' : mode}_pass\n`)
}

async function main() {
  const [mode, runtimeDirectory] = process.argv.slice(2)
  await runRenderPublicBetaSmoke({
    mode,
    runtimeDirectory,
    capabilityStatePath: process.env.NOTICEPILOT_RENDER_CAPABILITY_STATE_PATH,
    baseOrigin: process.env.NOTICEPILOT_RENDER_BASE_URL,
  })
}

if (import.meta.url === new URL(process.argv[1], 'file:').href) {
  try {
    await main()
  } catch {
    process.stderr.write('render public beta smoke failed\n')
    process.exitCode = 1
  }
}
