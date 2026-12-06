import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'

const BRIDGE_PATH = fileURLToPath(
  new URL('../../python/published_notice_subscription_bridge.py', import.meta.url),
)
const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const PROFILE_ID = `subprof_${'a'.repeat(32)}`
const FEED_ID = `feed_${'b'.repeat(32)}`
const MISSING_PREFERENCE_FEED_ID = `feed_${'c'.repeat(32)}`
const TOKEN = 'T'.repeat(43)

async function createStubFoundation() {
  const root = await mkdtemp(join(tmpdir(), 'noticepilot-published-subscription-'))
  await mkdir(join(root, 'persistence'))
  await writeFile(join(root, 'persistence', '__init__.py'), '')
  await writeFile(
    join(root, 'noticepilot_published_notice_subscription.py'),
    `from dataclasses import dataclass
class PublishedNoticeSubscriptionValidationError(ValueError): pass
class PublishedNoticeSubscriptionConflictError(RuntimeError): pass
class PublishedNoticeSubscriptionNotFoundError(RuntimeError): pass
class PublishedNoticeSubscriptionIntegrityError(RuntimeError): pass
class PublishedNoticeSubscriptionUnavailableError(RuntimeError): pass
def validate_published_notice_board_ids(value):
    order = ('504','715','717','719','720','721')
    candidate = tuple(value) if isinstance(value, list) else ()
    if not candidate or len(set(candidate)) != len(candidate) or candidate != tuple(item for item in order if item in candidate):
        raise PublishedNoticeSubscriptionValidationError('invalid board selection')
    return candidate
@dataclass(frozen=True)
class Provision:
    profile_id: str
    profile_revision: int
    feed_id: str
    calendar_name: str
    board_ids: tuple
    status: str
    token_fingerprint: str
    subscription_path: str
    issued_at: str
    persists_across_restart: bool = True
@dataclass(frozen=True)
class Status:
    profile_id: str
    profile_revision: int
    feed_id: str
    calendar_name: str
    board_ids: tuple
    status: str
    token_fingerprint: str
    created_at: str
    updated_at: str
    token_rotated_at: str
    persists_across_restart: bool = True
@dataclass(frozen=True)
class Resolved:
    profile_id: str
    profile_revision: int
    feed_id: str
    calendar_name: str
    board_ids: tuple
    status: str
def create_published_notice_subscription(*, database_url, calendar_name, board_ids):
    if calendar_name == 'invalid': raise PublishedNoticeSubscriptionValidationError('password SQL raw-token')
    return Provision('${PROFILE_ID}', 1, '${FEED_ID}', calendar_name, tuple(sorted(board_ids)), 'active', '012345abcdef', '/calendar/published/${TOKEN}.ics', '2026-08-17T00:00:00Z')
def get_published_notice_subscription_status(*, database_url, profile_id):
    if profile_id != '${PROFILE_ID}': raise PublishedNoticeSubscriptionNotFoundError('password SQL raw-token')
    return Status(profile_id, 1, '${FEED_ID}', '내 공지 일정', ('720','721'), 'active', '012345abcdef', '2026-08-17T00:00:00Z', '2026-08-17T00:00:00Z', '2026-08-17T00:00:00Z')
def replace_published_notice_subscription_profile(*, database_url, profile_id, expected_profile_revision, calendar_name, board_ids):
    if calendar_name == 'conflict': raise PublishedNoticeSubscriptionConflictError('password SQL raw-token')
    return Status(profile_id, expected_profile_revision + 1, '${FEED_ID}', calendar_name, tuple(sorted(board_ids)), 'active', '012345abcdef', '2026-08-17T00:00:00Z', '2026-08-17T01:00:00Z', '2026-08-17T00:00:00Z')
def rotate_published_notice_subscription_capability(*, database_url, profile_id):
    return Provision(profile_id, 1, '${FEED_ID}', '내 공지 일정', ('720','721'), 'active', 'fedcba987654', '/calendar/published/${'R'.repeat(43)}.ics', '2026-08-17T02:00:00Z')
def revoke_published_notice_subscription(*, database_url, profile_id):
    return Status(profile_id, 1, '${FEED_ID}', '내 공지 일정', ('720','721'), 'revoked', '012345abcdef', '2026-08-17T00:00:00Z', '2026-08-17T03:00:00Z', '2026-08-17T00:00:00Z')
def resolve_published_notice_subscription(*, database_url, token):
    if token == '${'I'.repeat(43)}': raise PublishedNoticeSubscriptionIntegrityError('password SQL raw-token')
    if token == '${'U'.repeat(43)}': raise PublishedNoticeSubscriptionUnavailableError('password SQL raw-token')
    if token == '${'P'.repeat(43)}': return Resolved('${PROFILE_ID}', 1, '${MISSING_PREFERENCE_FEED_ID}', '내 공지 일정', ('720','721'), 'active')
    if token != '${TOKEN}': return None
    return Resolved('${PROFILE_ID}', 1, '${FEED_ID}', '내 공지 일정', ('720','721'), 'active')
`,
  )
  await writeFile(
    join(root, 'persistence', 'postgres_published_notice_calendar_store.py'),
    `class PublishedNoticeCalendarStoreError(RuntimeError): pass
class PublishedNoticeCalendarStoreIntegrityError(PublishedNoticeCalendarStoreError): pass
class PostgresPublishedNoticeCalendarStore:
    def __init__(self, database_url): self.database_url = database_url
    def list_entries(self, institution_id, board_ids):
        assert institution_id == 'kangwon.ac.kr'
        count = 49 if tuple(board_ids) == ('720','721') else 0
        return tuple(range(count))
    def load_campus_preference(self, feed_id):
        if feed_id == '${MISSING_PREFERENCE_FEED_ID}': return None
        assert feed_id == '${FEED_ID}'
        return 'chuncheon-personal-preference'
`,
  )
  await writeFile(
    join(root, 'noticepilot_published_notice_ics.py'),
    `class PublishedNoticeIcsError(ValueError): pass
def serialize_published_notice_calendar_ics(*, calendar_name, entries):
    return ('BEGIN:VCALENDAR\\r\\nX-WR-CALNAME:' + calendar_name + '\\r\\nEND:VCALENDAR\\r\\n').encode('utf-8')
def project_personal_published_notice_entries(*, entries, preference):
    if preference is None: raise PublishedNoticeIcsError('entry_invalid')
    assert preference == 'chuncheon-personal-preference'
    assert len(entries) == 49
    return tuple(entries[:31])
def serialize_personal_published_notice_calendar_ics(*, calendar_name, entries, preference):
    project_personal_published_notice_entries(entries=entries, preference=preference)
    return serialize_published_notice_calendar_ics(calendar_name=calendar_name, entries=entries)
`,
  )
  return root
}

function runBridge(root, requests) {
  const result = spawnSync(
    PYTHON,
    ['-B', BRIDGE_PATH, '--foundation-root', root],
    {
      env: {
        ...process.env,
        NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL: 'postgresql://placeholder_test',
      },
      input: requests.map((request) => JSON.stringify(request)).join('\n') + '\n',
      encoding: 'utf8',
    },
  )
  assert.equal(result.status, 0, result.stderr)
  assert.equal(result.stderr, '')
  return result.stdout.trim().split('\n').map((line) => JSON.parse(line))
}

test('PN-SUB-BR-01 bridge frames every lifecycle operation and filtered render as strict DTOs', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))
  const responses = runBridge(root, [
    { id: '1', method: 'create_published_notice_subscription', params: { calendarName: '강원대학교 학생 공지', boardIds: ['504', '715', '717', '719', '720', '721'] } },
    { id: '2', method: 'get_published_notice_subscription_status', params: { profileId: PROFILE_ID } },
    { id: '3', method: 'replace_published_notice_subscription_profile', params: { profileId: PROFILE_ID, expectedProfileRevision: 1, calendarName: '강원대학교 학생 공지', boardIds: ['504', '715', '717', '719', '720', '721'] } },
    { id: '4', method: 'rotate_published_notice_subscription_capability', params: { profileId: PROFILE_ID } },
    { id: '5', method: 'revoke_published_notice_subscription', params: { profileId: PROFILE_ID } },
    { id: '6', method: 'render_published_notice_feed', params: { token: TOKEN } },
  ])

  assert.equal(responses.length, 6)
  assert.deepEqual(responses[0].result, {
    schemaVersion: 'noticepilot.publishedNoticeFeedProvisionResult.v0.1',
    profileId: PROFILE_ID,
    profileRevision: 1,
    feedId: FEED_ID,
    calendarName: '강원대학교 학생 공지',
    selection: { boardIds: ['504', '715', '717', '719', '720', '721'] },
    status: 'active',
    tokenFingerprint: '012345abcdef',
    subscriptionPath: `/calendar/published/${TOKEN}.ics`,
    issuedAt: '2026-08-17T00:00:00Z',
    persistsAcrossRestart: true,
  })
  assert.equal(Object.hasOwn(responses[1].result, 'subscriptionPath'), false)
  assert.equal(responses[2].result.profileRevision, 2)
  assert.deepEqual(responses[2].result.selection.boardIds, ['504', '715', '717', '719', '720', '721'])
  assert.match(responses[3].result.subscriptionPath, /^\/calendar\/published\//)
  assert.equal(responses[4].result.status, 'revoked')
  assert.deepEqual(responses[5], {
    id: '6',
    ok: true,
    result: {
      schemaVersion: 'noticepilot.publishedNoticeFeedRender.v0.1',
      eventCount: 31,
      bodyBase64: Buffer.from('BEGIN:VCALENDAR\r\nX-WR-CALNAME:내 공지 일정\r\nEND:VCALENDAR\r\n').toString('base64'),
    },
  })
})

test('PN-SUB-BR-02 bridge maps malformed, absent, conflict, integrity, and storage failures without details', async (t) => {
  const root = await createStubFoundation()
  t.after(() => rm(root, { recursive: true, force: true }))
  const responses = runBridge(root, [
    { id: '1', method: 'create_published_notice_subscription', params: { calendarName: 'invalid', boardIds: ['720'] } },
    { id: '2', method: 'get_published_notice_subscription_status', params: { profileId: `subprof_${'f'.repeat(32)}` } },
    { id: '3', method: 'replace_published_notice_subscription_profile', params: { profileId: PROFILE_ID, expectedProfileRevision: 1, calendarName: 'conflict', boardIds: ['720'] } },
    { id: '4', method: 'render_published_notice_feed', params: { token: 'N'.repeat(43) } },
    { id: '5', method: 'render_published_notice_feed', params: { token: 'I'.repeat(43) } },
    { id: '6', method: 'render_published_notice_feed', params: { token: 'U'.repeat(43) } },
    { id: '7', method: 'render_published_notice_feed', params: { token: 'P'.repeat(43) } },
    { id: '8', method: 'create_published_notice_subscription', params: { calendarName: '학생 공지', boardIds: ['721', '720'] } },
    { id: '9', method: 'create_published_notice_subscription', params: { calendarName: '학생 공지', boardIds: ['718'] } },
    { id: '10', method: 'create_published_notice_subscription', params: { calendarName: '학생 공지', boardIds: ['720'], extra: true } },
  ])
  assert.deepEqual(
    responses.map((response) => response.error.code),
    ['invalid_request', 'not_found', 'conflict', 'not_found', 'integrity_error', 'unavailable', 'integrity_error', 'invalid_request', 'invalid_request', 'invalid_request'],
  )
  assert.doesNotMatch(JSON.stringify(responses), /password|postgresql|SQL|raw-token|placeholder/i)
})
