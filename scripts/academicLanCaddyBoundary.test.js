import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

const caddyfile = readFileSync(
  new URL('../deploy/caddy/Caddyfile.lan', import.meta.url),
  'utf8',
)
const token = 'A'.repeat(43)
const calendarMatcher = /^\/calendar\/(?:[A-Za-z0-9_-]{32,256}|postgres\/[A-Za-z0-9_-]{32,256})\.ics$/
const exactMatcher = '^/calendar/(?:[A-Za-z0-9_-]{32,256}|postgres/[A-Za-z0-9_-]{32,256})\\.ics$'

test('LAN Caddy allows only the legacy and PostgreSQL academic capability paths', () => {
  assert.match(caddyfile, /method GET HEAD/)
  assert.match(caddyfile, /remote_ip \{\$NOTICEPILOT_LAN_CIDR\}/)
  assert.ok(caddyfile.includes(`vars_regexp {http.request.uri} ${exactMatcher}`))
  assert.match(caddyfile, /reverse_proxy 127\.0\.0\.1:3001/)

  for (const path of [
    `/calendar/${token}.ics`,
    `/calendar/postgres/${token}.ics`,
  ]) {
    assert.equal(calendarMatcher.test(path), true)
  }

  for (const path of [
    `/calendar/postgres/${token}.ics/extra`,
    `/calendar/postgres%2f${token}.ics`,
    `/calendar/postgres/${token}.ics/more`,
    `/calendar/postgres/${token}.ics?query=1`,
    `/calendar/postgres/${token}.ics#fragment`,
    '/api/subscription-feeds/academic',
  ]) {
    assert.equal(calendarMatcher.test(path), false)
  }
})

test('LAN Caddy keeps calendar delivery read-only and does not expose an API proxy', () => {
  assert.doesNotMatch(caddyfile, /handle_path/)
  assert.doesNotMatch(caddyfile, /reverse_proxy\s+[^\n]*\/api/)
  assert.doesNotMatch(caddyfile, /@calendar\s*\{[^}]*method[^}]*POST/s)
})
