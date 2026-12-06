import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createApp } from '../index.js'

const ADMIN_KEY = 'academic-runtime-admin-key-with-at-least-32-bytes'

test('AR-APP-01 academic runtime startup requires loopback, key, and database URL', () => {
  const factory = () => ({})
  assert.throws(
    () => createApp({
      academicRuntimeEnabled: true,
      academicRuntimeHost: '0.0.0.0',
      academicRuntimeAdminKey: ADMIN_KEY,
      academicRuntimeDatabaseUrl: 'postgresql://noticepilot_test',
      academicRuntimeGatewayFactory: factory,
    }),
    (error) => error.code === 'ACADEMIC_RUNTIME_LOOPBACK_REQUIRED',
  )
  assert.throws(
    () => createApp({
      academicRuntimeEnabled: true,
      academicRuntimeAdminKey: 'short',
      academicRuntimeDatabaseUrl: 'postgresql://noticepilot_test',
      academicRuntimeGatewayFactory: factory,
    }),
    (error) => error.code === 'ACADEMIC_RUNTIME_ADMIN_KEY_REQUIRED',
  )
  assert.throws(
    () => createApp({
      academicRuntimeEnabled: true,
      academicRuntimeAdminKey: ADMIN_KEY,
      academicRuntimeDatabaseUrl: '',
      academicRuntimeGatewayFactory: factory,
    }),
    (error) => error.code === 'ACADEMIC_RUNTIME_DATABASE_URL_REQUIRED',
  )
})

test('AR-APP-02 academic and S-Lite runtimes remain independently closeable', async () => {
  let academicClosed = 0
  let sliteClosed = 0
  const app = createApp({
    academicRuntimeEnabled: true,
    academicRuntimeAdminKey: ADMIN_KEY,
    academicRuntimeDatabaseUrl: 'postgresql://noticepilot_test',
    academicRuntimeGateway: { close: async () => { academicClosed += 1 } },
    sliteFeedEnabled: true,
    sliteFeedAdminKey: ADMIN_KEY,
    sliteFeedDatabasePath: '/tmp/academic-runtime-slite.sqlite3',
    sliteFeedGateway: { close: async () => { sliteClosed += 1 } },
  })
  await app.locals.closeApplication()
  await app.locals.closeApplication()
  assert.equal(academicClosed, 1)
  assert.equal(sliteClosed, 1)
})
