import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import {
  defaultWorkspaceTab,
  resolveWorkspaceRoute,
  subscriptionWorkspaceHash,
  workspaceTabHashes,
  workspaceTabs,
} from './workspaceRoute.js'

test('subscription is the canonical default workspace route', () => {
  assert.equal(workspaceTabs.subscription, 'subscription')
  assert.equal(defaultWorkspaceTab, workspaceTabs.subscription)
  assert.equal(subscriptionWorkspaceHash, '#subscription')
  assert.deepEqual(resolveWorkspaceRoute(''), {
    workspaceId: workspaceTabs.subscription,
    hash: subscriptionWorkspaceHash,
  })
  assert.deepEqual(resolveWorkspaceRoute('#subscription'), {
    workspaceId: workspaceTabs.subscription,
    hash: subscriptionWorkspaceHash,
  })
})

test('legacy calendar and unknown hashes normalize to subscription', () => {
  for (const hash of ['#calendar', '#unknown']) {
    assert.deepEqual(resolveWorkspaceRoute(hash), {
      workspaceId: workspaceTabs.subscription,
      hash: subscriptionWorkspaceHash,
    })
  }
})

test('analyze remains its own canonical workspace route', () => {
  assert.equal(workspaceTabs.analyze, 'analyze')
  assert.equal(workspaceTabHashes.analyze, '#analyze')
  assert.deepEqual(resolveWorkspaceRoute('#analyze'), {
    workspaceId: workspaceTabs.analyze,
    hash: '#analyze',
  })
})

test('header brand and CTA use the canonical subscription hash', async () => {
  const source = await readFile(new URL('../components/Header.jsx', import.meta.url), 'utf8')
  assert.match(source, /import\s+\{\s*subscriptionWorkspaceHash\s*\}/)
  assert.equal((source.match(/href=\{subscriptionWorkspaceHash\}/g) || []).length, 2)
})
