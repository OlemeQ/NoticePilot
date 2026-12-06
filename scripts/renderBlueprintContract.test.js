import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8')
const blueprint = read('render.yaml')

function assertDemoBlueprint(source) {
  assert.match(source, /^previews:\n  generation: off$/m)
  assert.equal((source.match(/^  -(?:\s|$)/gm) ?? []).length, 1, 'exactly one service is allowed')
  assert.match(source, /^  - type: web$/m)
  assert.match(source, /^    runtime: docker$/m)
  assert.match(source, /^    dockerfilePath: \.\/Dockerfile$/m)
  assert.match(source, /^    dockerContext: \.$/m)
  assert.match(source, /^    autoDeployTrigger: off$/m)
  assert.match(source, /^    healthCheckPath: \/api\/health$/m)
  assert.doesNotMatch(source, /^\s*(?:repo|branch):/m, 'use the repository containing the Blueprint')
  assert.doesNotMatch(source, /^\s*(?:databases|envVars|disk|customDomains):/m, 'demo requires no provisioned data or credentials')
  assert.doesNotMatch(source, /^\s*maxShutdownDelaySeconds:/m, 'the Free web service must omit maxShutdownDelaySeconds')
}

test('Render Blueprint deploys a single repository-relative Docker demo', () => {
  assertDemoBlueprint(blueprint)
})

test('Render Blueprint rejects a bare-dash second service', () => {
  assert.throws(() => assertDemoBlueprint(blueprint + '\n  -\n    type: worker\n'), /exactly one service/)
})

test('Render Blueprint rejects an unsupported free service shutdown delay', () => {
  assert.throws(() => assertDemoBlueprint(blueprint + '    maxShutdownDelaySeconds: 30\n'), /Free web service/)
})

test('Render Blueprint rejects a hard-coded source repository URL and branch', () => {
  for (const extra of ['    repo: https://example.org/private.git\n', '    branch: private-deployment\n']) {
    assert.throws(() => assertDemoBlueprint(blueprint + extra), /repository containing the Blueprint/)
  }
})

test('Render Blueprint rejects database dependencies and credential configuration', () => {
  for (const extra of ['databases: []\n', '    envVars:\n      - key: EXAMPLE\n        value: sample\n']) {
    assert.throws(() => assertDemoBlueprint(blueprint + extra), /no provisioned data or credentials/)
  }
})

test('the install guide describes the database-free default and the optional template', () => {
  const guide = read('docs/INSTALL.md')
  assert.match(guide, /\[Render Blueprint\]\(\.\.\/render\.yaml\)/)
  assert.match(guide, /automatic deployment off/)
  assert.doesNotMatch(guide, /\/Users\/|NOTICEPILOT_RENDER_CAPABILITY_STATE_PATH/)
})
