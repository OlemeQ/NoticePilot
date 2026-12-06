import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8')

test('the default container starts the database-free demo', () => {
  assert.match(read('Dockerfile'), /FROM runtime AS demo[\s\S]+ENTRYPOINT .*deploy\/demo\/entrypoint\.sh/)
  const compose = read('compose.yaml')
  assert.match(compose, /target: demo/)
  assert.match(compose, /127\.0\.0\.1:8080:8080/)
  assert.doesNotMatch(compose, /DATABASE_URL|POSTGRES_PASSWORD/)
})

test('the demo proxy keeps subscription and provisioning routes outside the SPA fallback', () => {
  const caddy = read('deploy/demo/Caddyfile')
  assert.match(caddy, /method POST\s+path \/api\/analyze/)
  assert.match(caddy, /path \/api \/api\/\* \/calendar \/calendar\/\* \/subscription-feeds \/subscription-feeds\/\*/)
  assert.match(caddy, /handle @reserved\s*\{\s*header Cache-Control no-store\s+respond "not found" 404/)
  assert.match(read('deploy/demo/entrypoint.sh'), /env -i PATH=.* HOST=127\.0\.0\.1 PORT=3001/)
})
