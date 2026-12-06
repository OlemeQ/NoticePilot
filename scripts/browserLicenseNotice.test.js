import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { createServer } from 'node:http'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'
import { build } from 'vite'

const root = new URL('../', import.meta.url)
const run = promisify(execFile)
const noticeName = 'third-party-licenses.md'

test('the browser build ships the full MIT notices for bundled packages and generated runtimes', async () => {
  const { output } = await build({
    root: fileURLToPath(root),
    logLevel: 'error',
    build: { write: false },
  })
  const asset = output.find(item => item.fileName === noticeName)
  assert.equal(asset?.type, 'asset', 'the browser build must emit third-party-licenses.md')
  const notice = String(asset.source)
  for (const file of ['LICENSE', 'licenses/vite-react-template.txt']) {
    const licenseAsset = output.find(item => item.fileName === file)
    assert.equal(licenseAsset?.type, 'asset', `the browser build must emit ${file}`)
    assert.deepEqual(Buffer.from(licenseAsset.source), await readFile(new URL(file, root)))
  }
  const modules = output.flatMap(item => item.type === 'chunk' ? item.moduleIds : [])
  const packages = new Set(modules.flatMap(id => {
    const match = id.match(/\/node_modules\/((?:@[^/]+\/)?[^/]+)\//)
    return match ? [match[1]] : []
  }))

  for (const name of ['react', 'react-dom', 'scheduler']) {
    assert.ok(packages.has(name), `the browser bundle should contain ${name}`)
    const dir = new URL(`node_modules/${name}/`, root)
    const { version } = JSON.parse(await readFile(new URL('package.json', dir), 'utf8'))
    const license = (await readFile(new URL('LICENSE', dir), 'utf8')).trim()
    assert.ok(notice.includes(`## ${name} - ${version} (MIT)\n\n${license}\n`),
      `the complete installed MIT notice must follow the ${name} heading`)
  }

  for (const name of packages) {
    assert.ok(notice.includes(`\n## ${name} - `), `missing bundled package notice for ${name}`)
  }
  for (const [id, copyright] of [
    ['\0vite/modulepreload-polyfill.js', 'VoidZero Inc. and Vite contributors'],
    ['\0rolldown/runtime.js', 'VoidZero Inc. & Contributors'],
  ]) {
    assert.ok(modules.includes(id), `the browser bundle should contain ${id.slice(1)}`)
    assert.ok(notice.includes(copyright), `missing generated runtime notice for ${id.slice(1)}`)
  }
  const upstreamNotices = (await readFile(new URL('licenses/rolldown-1.1.5-third-party.txt', root), 'utf8')).trim()
  assert.ok(notice.includes(upstreamNotices), 'missing the upstream notices shipped with the Rolldown runtime')
})

test('the HTTP verifier detects a missing notice, redirects, a SPA fallback, and altered bytes', async t => {
  const expected = Buffer.from('# Licenses\n\nBrowser notice fixture.\n')
  const directory = await mkdtemp(join(tmpdir(), 'noticepilot-browser-notice-'))
  t.after(() => rm(directory, { recursive: true }))
  const expectedFile = join(directory, noticeName)
  await writeFile(expectedFile, expected)

  let reply = { status: 200, type: 'text/markdown; charset=utf-8', body: expected }
  const server = createServer((request, response) => {
    if (request.url !== `/${noticeName}` || request.headers.authorization || request.headers.cookie) {
      response.writeHead(403).end()
      return
    }
    const headers = { 'Content-Type': reply.type }
    if (reply.status === 302) headers.Location = '/'
    response.writeHead(reply.status, headers).end(reply.body)
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  t.after(() => new Promise((resolve, reject) => server.close(error => error ? reject(error) : resolve())))
  const origin = `http://127.0.0.1:${server.address().port}`
  const verifier = fileURLToPath(new URL('scripts/verify-browser-license-response.mjs', root))
  const verify = () => run(process.execPath, [verifier, origin, expectedFile])

  const { stdout } = await verify()
  assert.match(stdout, /\b[0-9a-f]{64}\b/)
  for (const [status, type, body, error] of [
    [404, 'text/plain', 'not found', /HTTP 404/],
    [302, 'text/plain', '', /HTTP 302/],
    [200, 'text/html; charset=utf-8', '<!doctype html><title>SPA fallback</title>', /content type/],
    [200, 'text/markdown', '<!doctype html><title>SPA fallback</title>', /built notice/],
    [200, 'text/markdown', '# Licenses\n', /built notice/],
  ]) {
    reply = { status, type, body }
    await assert.rejects(verify(), { code: 1, stderr: error })
  }
})
