import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import {
  createApp,
  isFeedLoopbackHost,
  isReferenceFeedLoopbackHost,
} from '../index.js'

const ADMIN_KEY = 'A'.repeat(32)
const DISABLED_RUNTIME_OPTIONS = Object.freeze({
  referenceFeedEnabled: false,
  sliteFeedEnabled: false,
  academicRuntimeEnabled: false,
  academicDirectFeedEnabled: false,
  academicDirectFeedProvisioningEnabled: false,
  publishedNoticeSubscriptionEnabled: false,
})

function expectStartupError(options, { code, message }) {
  let factoryCalls = 0
  const factory = () => {
    factoryCalls += 1
    return {}
  }

  assert.throws(
    () =>
      createApp({
        ...DISABLED_RUNTIME_OPTIONS,
        ...options,
        referenceFeedGatewayFactory: factory,
        sliteFeedGatewayFactory: factory,
        academicRuntimeGatewayFactory: factory,
        publishedNoticeSubscriptionGatewayFactory: factory,
      }),
    (error) => {
      assert.equal(error instanceof Error, true)
      assert.equal(error.code, code)
      assert.equal(error.message, message)
      return true
    },
  )
  assert.equal(factoryCalls, 0)
}

test('R4-2-VAL-01 loopback host exports preserve numeric IPv4 and IPv6 semantics', () => {
  assert.equal(isReferenceFeedLoopbackHost, isFeedLoopbackHost)

  for (const host of [
    '127.0.0.1',
    '127.255.255.255',
    ' 127.0.0.2 ',
    '::1',
    '[::1]',
    '0:0:0:0:0:0:0:1',
  ]) {
    assert.equal(isFeedLoopbackHost(host), true, host)
  }

  for (const host of [
    'localhost',
    '0.0.0.0',
    '::',
    '[::]',
    '::ffff:127.0.0.1',
    '192.168.0.10',
    '',
    null,
  ]) {
    assert.equal(isFeedLoopbackHost(host), false, String(host))
  }
})

test('R4-2-VAL-02 feed validation preserves exact error precedence and diagnostics', (t) => {
  const temporaryRoot = mkdtempSync(join(tmpdir(), 'noticepilot-r4-2-validation-'))
  t.after(() => rmSync(temporaryRoot, { recursive: true, force: true }))
  const missingFoundationRoot = join(temporaryRoot, 'missing-foundation')

  const cases = [
    {
      options: {
        referenceFeedEnabled: true,
        sliteFeedEnabled: true,
        referenceFeedHost: '0.0.0.0',
        sliteFeedHost: '0.0.0.0',
      },
      code: 'FEED_MODES_MUTUALLY_EXCLUSIVE',
      message: 'Reference feed mode and S-Lite feed mode are mutually exclusive.',
    },
    {
      options: { referenceFeedEnabled: true, referenceFeedHost: 'localhost' },
      code: 'REFERENCE_FEED_LOOPBACK_REQUIRED',
      message: 'Reference feed mode requires a loopback-only server host.',
    },
    {
      options: {
        sliteFeedEnabled: true,
        sliteFeedHost: '0.0.0.0',
        sliteFeedAdminKey: 'short',
        sliteFeedDatabasePath: 'relative.sqlite3',
      },
      code: 'SLITE_FEED_LOOPBACK_REQUIRED',
      message: 'S-Lite feed mode requires a loopback-only server host.',
    },
    {
      options: {
        sliteFeedEnabled: true,
        sliteFeedHost: '127.0.0.1',
        sliteFeedAdminKey: 'short',
        sliteFeedDatabasePath: 'relative.sqlite3',
      },
      code: 'SLITE_ADMIN_KEY_REQUIRED',
      message: 'S-Lite feed mode requires a 32-256 character base64url administrator key.',
    },
    {
      options: {
        sliteFeedEnabled: true,
        sliteFeedHost: '127.0.0.1',
        sliteFeedAdminKey: ADMIN_KEY,
        sliteFeedDatabasePath: 'relative.sqlite3',
        sliteFeedFoundationRoot: missingFoundationRoot,
      },
      code: 'SLITE_DATABASE_PATH_REQUIRED',
      message: 'S-Lite feed mode requires an absolute SQLite database path.',
    },
    {
      options: {
        sliteFeedEnabled: true,
        sliteFeedHost: '127.0.0.1',
        sliteFeedAdminKey: ADMIN_KEY,
        sliteFeedDatabasePath: join(temporaryRoot, 'slite.sqlite3'),
        sliteFeedFoundationRoot: missingFoundationRoot,
      },
      code: 'SLITE_FOUNDATION_ROOT_REQUIRED',
      message: 'S-Lite Foundation root must be an absolute existing directory.',
    },
  ]

  for (const { options, code, message } of cases) {
    expectStartupError(options, { code, message })
  }
})

test('R4-2-VAL-03 academic validation preserves mode relationships and shared gateway ordering', () => {
  const cases = [
    {
      options: {
        academicRuntimeEnabled: true,
        academicRuntimeHost: '0.0.0.0',
        academicRuntimeAdminKey: 'short',
        academicRuntimeDatabaseUrl: '',
      },
      code: 'ACADEMIC_RUNTIME_LOOPBACK_REQUIRED',
      message: 'Academic runtime requires a loopback-only server host.',
    },
    {
      options: {
        academicRuntimeEnabled: true,
        academicRuntimeHost: '127.0.0.1',
        academicRuntimeAdminKey: 'short',
        academicDirectFeedEnabled: true,
        academicDirectFeedHost: '0.0.0.0',
        academicRuntimeDatabaseUrl: '',
      },
      code: 'ACADEMIC_RUNTIME_ADMIN_KEY_REQUIRED',
      message: 'Academic runtime requires a 32-256 character base64url administrator key.',
    },
    {
      options: {
        academicRuntimeEnabled: true,
        academicRuntimeHost: '127.0.0.1',
        academicRuntimeAdminKey: ADMIN_KEY,
        academicDirectFeedEnabled: true,
        academicDirectFeedHost: '0.0.0.0',
        academicRuntimeDatabaseUrl: '',
      },
      code: 'ACADEMIC_DIRECT_FEED_LOOPBACK_REQUIRED',
      message: 'Academic direct feed requires a loopback-only server host.',
    },
    {
      options: {
        academicDirectFeedProvisioningEnabled: true,
        academicDirectFeedHost: '0.0.0.0',
        academicRuntimeDatabaseUrl: '',
      },
      code: 'ACADEMIC_DIRECT_FEED_PROVISIONING_LOOPBACK_REQUIRED',
      message: 'Academic direct-feed provisioning requires a loopback-only server host.',
    },
    {
      options: {
        academicDirectFeedProvisioningEnabled: true,
        academicDirectFeedHost: '127.0.0.1',
        academicRuntimeDatabaseUrl: '',
      },
      code: 'ACADEMIC_DIRECT_FEED_PROVISIONING_REQUIRES_RENDERING',
      message: 'Academic direct-feed provisioning requires academic direct-feed rendering.',
    },
    {
      options: {
        academicDirectFeedEnabled: true,
        academicDirectFeedHost: '127.0.0.1',
        academicRuntimeDatabaseUrl: '',
      },
      code: 'ACADEMIC_RUNTIME_DATABASE_URL_REQUIRED',
      message: 'Academic runtime requires a PostgreSQL database URL.',
    },
  ]

  for (const { options, code, message } of cases) {
    expectStartupError(options, { code, message })
  }
})

test('R4-2-VAL-04 published-notice validation preserves host, key, and database ordering', () => {
  const cases = [
    {
      options: {
        publishedNoticeSubscriptionEnabled: true,
        publishedNoticeSubscriptionHost: '0.0.0.0',
        publishedNoticeSubscriptionAdminKey: 'short',
        publishedNoticeSubscriptionDatabaseUrl: '',
      },
      code: 'PUBLISHED_NOTICE_SUBSCRIPTION_LOOPBACK_REQUIRED',
      message: 'Published-notice subscription runtime requires a loopback-only server host.',
    },
    {
      options: {
        publishedNoticeSubscriptionEnabled: true,
        publishedNoticeSubscriptionHost: '127.0.0.1',
        publishedNoticeSubscriptionAdminKey: 'short',
        publishedNoticeSubscriptionDatabaseUrl: '',
      },
      code: 'PUBLISHED_NOTICE_SUBSCRIPTION_ADMIN_KEY_REQUIRED',
      message: 'Published-notice subscription runtime requires a 32-256 character base64url administrator key.',
    },
    {
      options: {
        publishedNoticeSubscriptionEnabled: true,
        publishedNoticeSubscriptionHost: '127.0.0.1',
        publishedNoticeSubscriptionAdminKey: ADMIN_KEY,
        publishedNoticeSubscriptionDatabaseUrl: '',
      },
      code: 'PUBLISHED_NOTICE_SUBSCRIPTION_DATABASE_URL_REQUIRED',
      message: 'Published-notice subscription runtime requires a PostgreSQL database URL.',
    },
  ]

  for (const { options, code, message } of cases) {
    expectStartupError(options, { code, message })
  }
})

test('R4-2-VAL-05 disabled runtimes ignore their guarded configuration and factories', async () => {
  let factoryCalls = 0
  const factory = () => {
    factoryCalls += 1
    return {}
  }
  const app = createApp({
    ...DISABLED_RUNTIME_OPTIONS,
    referenceFeedHost: '0.0.0.0',
    sliteFeedHost: '0.0.0.0',
    sliteFeedAdminKey: 'short',
    sliteFeedDatabasePath: 'relative.sqlite3',
    sliteFeedFoundationRoot: 'relative-foundation',
    academicRuntimeHost: '0.0.0.0',
    academicDirectFeedHost: '0.0.0.0',
    academicRuntimeAdminKey: 'short',
    academicRuntimeDatabaseUrl: '',
    publishedNoticeSubscriptionHost: '0.0.0.0',
    publishedNoticeSubscriptionAdminKey: 'short',
    publishedNoticeSubscriptionDatabaseUrl: '',
    referenceFeedGatewayFactory: factory,
    sliteFeedGatewayFactory: factory,
    academicRuntimeGatewayFactory: factory,
    publishedNoticeSubscriptionGatewayFactory: factory,
  })

  assert.equal(factoryCalls, 0)
  await app.locals.closeApplication()
})
