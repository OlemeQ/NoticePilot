import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const workflowDirectory = fileURLToPath(new URL('../.github/workflows/', import.meta.url))
const validator = fileURLToPath(new URL('./verify-public-workflow.rb', import.meta.url))
const workflow = readFileSync(join(workflowDirectory, 'ci.yml'), 'utf8')

function check(directory) {
  const result = spawnSync('ruby', [validator, directory], { encoding: 'utf8', timeout: 5000 })
  assert.ifError(result.error)
  return result
}

function fixture(t, body) {
  const directory = mkdtempSync(join(tmpdir(), 'noticepilot-ci-contract-'))
  t.after(() => rmSync(directory, { recursive: true, force: true }))
  writeFileSync(join(directory, 'ci.yml'), body)
  return directory
}

test('the published workflow passes the structural CI policy', () => {
  const result = check(workflowDirectory)
  assert.equal(result.status, 0, result.stderr)
})

test('equivalent quoted YAML keys and flow mappings pass', (t) => {
  const equivalent = workflow
    .replace('on:\n', '"on":\n')
    .replace('permissions:\n  contents: read', 'permissions: { contents: "read" }')
    .replace('name: CI', 'name: CI # workflow_run, write-all, and self-hosted are rejected by policy')
  const result = check(fixture(t, equivalent))
  assert.equal(result.status, 0, result.stderr)
})

for (const declaration of ['pull_request: null', 'pull_request: ~', 'pull_request: {}']) {
  test(`the public CI policy accepts an unrestricted ${declaration}`, (t) => {
    const equivalent = workflow.replace('  pull_request:\n', `  ${declaration}\n`)
    assert.notEqual(equivalent, workflow)
    const result = check(fixture(t, equivalent))
    assert.equal(result.status, 0, result.stderr)
  })
}

const rejected = [
  ['pull_request paths filter', '  pull_request:\n', '  pull_request:\n    paths: [docs/**]\n', /pull_request event options/],
  ['pull_request paths-ignore filter', '  pull_request:\n', '  pull_request:\n    paths-ignore: [docs/**]\n', /pull_request event options/],
  ['pull_request branches filter', '  pull_request:\n', '  pull_request:\n    branches: [main]\n', /pull_request event options/],
  ['pull_request branches-ignore filter', '  pull_request:\n', '  pull_request:\n    branches-ignore: [main]\n', /pull_request event options/],
  ['pull_request activity filter', '  pull_request:\n', '  pull_request:\n    types: [opened]\n', /pull_request event options/],
  ['pull_request sequence value', '  pull_request:\n', '  pull_request: []\n', /pull_request event options/],
  ['pull_request string value', '  pull_request:\n', '  pull_request: "null"\n', /pull_request event options/],
  ['workflow write permission', 'permissions:\n  contents: read', 'permissions: { contents: write }', /permission/],
  ['workflow-wide write access', 'permissions:\n  contents: read', 'permissions: write-all', /permission/],
  ['implicit default permissions', 'permissions:\n  contents: read\n\n', '', /permission/],
  ['job write override', '    runs-on:', '    permissions: { pull-requests: write }\n    runs-on:', /permission/],
  ['job OIDC override', '    runs-on:', '    permissions: { "id-token": "write" }\n    runs-on:', /permission/],
  ['workflow OIDC grant', '  contents: read', '  contents: read\n  id-token: write', /permission/],
  ['self-hosted runner array', 'runs-on: ubuntu-24.04', 'runs-on: [ubuntu-24.04, self-hosted]', /runner/],
  ['dynamic runner', 'runs-on: ubuntu-24.04', 'runs-on: ${{ vars.RUNNER }}', /runner/],
  ['unapproved runner label', 'runs-on: ubuntu-24.04', 'runs-on: a-private-runner', /runner/],
  ['privileged pull request event', '  pull_request:', '  "pull_request_target":', /event/],
  ['workflow-run event', '  pull_request:', '  workflow_run:', /event/],
  ['unapproved dispatch event', '  workflow_dispatch:', '  repository_dispatch:', /event/],
  ['default checkout credentials', '          persist-credentials: false\n', '', /persist-credentials/],
  ['persisted checkout credentials', 'persist-credentials: false', 'persist-credentials: true', /persist-credentials/],
  ['custom checkout token', '          fetch-depth: 1', '          fetch-depth: 1\n          token: ${{ github.token }}', /checkout/],
  ['enabled Node cache', 'package-manager-cache: false', 'package-manager-cache: true', /cache/],
  ['unverified action', 'actions/setup-node@', 'someone/setup-node@', /action/],
  ['reusable workflow', '    runs-on: ubuntu-24.04', '    uses: ./.github/workflows/another.yml', /reusable/],
  ['unapproved secret input', "      CI: 'true'", '      CI: ${{ secrets.PUBLISH_TOKEN }}', /secret/],
  ['automatic merge command', 'run: npm run ci:javascript', 'run: gh pr merge --auto', /shell command/],
  ['automatic merge API', 'run: npm run ci:javascript', 'run: gh api graphql -f query=enablePullRequestAutoMerge', /shell command/],
  ['continued security-gate failures', '        run: npm run ci:javascript', '        continue-on-error: true\n        run: npm run ci:javascript', /continue-on-error/],
  ['duplicate permissions', 'permissions:\n  contents: read', 'permissions: { contents: write }\npermissions: { contents: read }', /duplicate/],
  ['YAML aliases', 'permissions:\n  contents: read', 'permissions: &token { contents: read }\nenv: *token', /alias|anchor/],
]

for (const [name, before, after, message] of rejected) {
  test(`the public CI policy rejects ${name}`, (t) => {
    assert.ok(workflow.includes(before))
    const result = check(fixture(t, workflow.replace(before, () => after)))
    assert.equal(result.status, 1, result.stderr)
    assert.match(result.stderr, message)
  })
}

test('a new unsafe YAML workflow cannot bypass validation of the inventory', (t) => {
  const directory = fixture(t, workflow)
  writeFileSync(join(directory, 'extra.yaml'), workflow.replace('contents: read', 'contents: write'))
  const result = check(directory)
  assert.equal(result.status, 1)
  assert.match(result.stderr, /extra\.yaml.*permission/)
})

test('a new safe workflow still requires public inventory review', (t) => {
  const directory = fixture(t, workflow)
  writeFileSync(join(directory, 'extra.yml'), workflow)
  const result = check(directory)
  assert.equal(result.status, 1)
  assert.match(result.stderr, /reviewed workflow inventory/)
})

test('a symbolic link cannot substitute for a reviewed workflow', (t) => {
  const directory = fixture(t, workflow)
  symlinkSync(join(directory, 'ci.yml'), join(directory, 'extra.yml'))
  const result = check(directory)
  assert.equal(result.status, 1)
  assert.match(result.stderr, /extra\.yml.*regular workflow file/)
})
