import assert from 'node:assert/strict'
import test from 'node:test'
import {
  generateIcs,
  getExportableCalendarEvents,
} from './generateIcs.js'

function calendarEvent(overrides = {}) {
  return {
    id: 'event-1',
    title: 'Application deadline',
    startDate: '2026-08-16',
    description: 'Submit the application.',
    selected: true,
    ...overrides,
  }
}

function analysisResult(calendarEvents) {
  return { calendarEvents }
}

function unfoldIcs(value) {
  return value.replace(/\r\n[ \t]/gu, '')
}

test('exports only selected valid all-day events with an exclusive next-day DTEND', () => {
  const selectedLeapDay = calendarEvent({
    id: 'leap-day',
    startDate: '2024-02-29',
  })
  const unselected = calendarEvent({ id: 'unselected', selected: false })
  const impossibleDate = calendarEvent({ id: 'invalid', startDate: '2026-02-30' })
  const result = analysisResult([selectedLeapDay, unselected, impossibleDate])

  assert.deepEqual(getExportableCalendarEvents(result), [selectedLeapDay])

  const ics = generateIcs(result)
  assert.match(ics, /BEGIN:VEVENT\r\n/u)
  assert.match(ics, /DTSTART;VALUE=DATE:20240229\r\n/u)
  assert.match(ics, /DTEND;VALUE=DATE:20240301\r\n/u)
  assert.doesNotMatch(ics, /UID:unselected@/u)
  assert.doesNotMatch(ics, /UID:invalid@/u)
})

test('keeps the UID deterministic for repeated exports of the same event', () => {
  const result = analysisResult([calendarEvent()])

  const firstExport = generateIcs(result)
  const secondExport = generateIcs(result)

  assert.equal(firstExport, secondExport)
  assert.match(
    firstExport,
    /\r\nUID:event-1-2026-08-16@noticepilot\.example\r\n/u,
  )
})

test('normalizes newline sequences and strips control characters from ICS TEXT fields', () => {
  const result = analysisResult([
    calendarEvent({
      id: 'event\r\nX-ID-INJECTION:1\u0000',
      title:
        'Safe\r\nATTENDEE:mailto:evil@example.com\rX-ALT:bad\nFinal\u0000\u001f\u007f',
      description: 'slash\\comma,semi;tab\tbell\u0007done',
    }),
  ])

  const ics = generateIcs(result)
  const unfolded = unfoldIcs(ics)
  const contentWithoutLineEndings = ics.replaceAll('\r\n', '')

  assert.equal(/[\u0000-\u001f\u007f]/u.test(contentWithoutLineEndings), false)
  assert.match(
    unfolded,
    /\r\nUID:event\\nX-ID-INJECTION:1-2026-08-16@noticepilot\.example\r\n/u,
  )
  assert.match(
    unfolded,
    /\r\nSUMMARY:Safe\\nATTENDEE:mailto:evil@example\.com\\nX-ALT:bad\\nFinal\r\n/u,
  )
  assert.match(
    unfolded,
    /\r\nDESCRIPTION:slash\\\\comma\\,semi\\;tabbelldone\r\n/u,
  )
  assert.equal(
    ics.split('\r\n').some((line) => (
      line.startsWith('ATTENDEE:')
      || line.startsWith('X-ALT:')
      || line.startsWith('X-ID-INJECTION:')
    )),
    false,
  )
})

test('folds long UTF-8 content lines to at most 75 octets without splitting characters', () => {
  const title = `${'한글📅'.repeat(24)} deadline`
  const description = `${'A'.repeat(80)}${'일정📌'.repeat(18)} 끝`
  const ics = generateIcs(analysisResult([
    calendarEvent({ title, description }),
  ]))
  const physicalLines = ics.split('\r\n')
  const unfolded = unfoldIcs(ics)

  for (const line of physicalLines) {
    assert.ok(
      Buffer.byteLength(line, 'utf8') <= 75,
      `${Buffer.byteLength(line, 'utf8')} octets: ${line}`,
    )
  }
  assert.ok(physicalLines.filter((line) => line.startsWith(' ')).length >= 2)
  assert.ok(unfolded.includes(`SUMMARY:${title}\r\n`))
  assert.ok(unfolded.includes(`DESCRIPTION:${description}\r\n`))
  assert.equal(Buffer.from(ics, 'utf8').toString('utf8'), ics)
})
