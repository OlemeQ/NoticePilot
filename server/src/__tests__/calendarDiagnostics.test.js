import assert from 'node:assert/strict'
import { mkdtempSync, realpathSync, readFileSync, readdirSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'

test('diagnostic writer retains bounded private records and excludes arbitrary input', async (t) => {
  const { createCalendarDiagnosticWriter } = await import('../../../shared/calendarDiagnostics.js')
  const directory = realpathSync(mkdtempSync(join(tmpdir(), 'noticepilot-diagnostics-')))
  t.after(() => rmSync(directory, { recursive: true, force: true }))
  const write = createCalendarDiagnosticWriter({ directory, channel: 'server', maxBytes: 512 })
  for (let i = 0; i < 40; i += 1) {
    assert.equal(write({ event: 'request_finished', route: 'published', method: 'GET', status: 503,
      reason: 'timeout', durationMs: i, url: '/calendar/published/SECRET.ics', error: 'SECRET',
      headers: { Authorization: 'SECRET' }, body: 'SECRET' }), true)
  }
  const files = readdirSync(directory)
  assert.equal(files.length, 2)
  for (const file of files) {
    const path = join(directory, file)
    assert.ok(statSync(path).size <= 512)
    assert.equal(statSync(path).mode & 0o777, 0o600)
    const text = readFileSync(path, 'utf8')
    assert.doesNotMatch(text, /SECRET|Authorization|headers|body|url|error/)
    for (const line of text.trim().split('\n')) {
      const record = JSON.parse(line)
      assert.match(record.at, /^\d{4}-\d\d-\d\dT/)
      assert.equal(record.reason, 'timeout')
    }
  }
  assert.equal(write({ event: 'SECRET\nforged' }), false)
  assert.equal(write({ event: 'request_finished', reason: 'SECRET' }), false)
})

test('diagnostic writer refuses symlink and hard-link targets without changing them', async (t) => {
  const { createCalendarDiagnosticWriter } = await import('../../../shared/calendarDiagnostics.js')
  const { linkSync } = await import('node:fs')
  for (const link of [symlinkSync, linkSync]) {
    const directory = realpathSync(mkdtempSync(join(tmpdir(), 'noticepilot-diagnostics-link-')))
    t.after(() => rmSync(directory, { recursive: true, force: true }))
    const target = join(directory, 'untouched')
    writeFileSync(target, 'private-original', { mode: 0o600 })
    link(target, join(directory, 'server.0.jsonl'))
    const write = createCalendarDiagnosticWriter({ directory, channel: 'server' })
    assert.equal(write({ event: 'request_finished' }), false)
    assert.equal(readFileSync(target, 'utf8'), 'private-original')
  }
})
