import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { copyFile, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { after, before, test } from 'node:test'
import { createApp } from '../index.js'
import { buildSliteFoundation, materializeSliteFoundationFixture } from './support/sliteFoundationFixture.js'

const ADMIN_KEY = 'admin-key-with-at-least-thirty-two-bytes-1234'
const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const MAINTENANCE_PATH = fileURLToPath(
  new URL('../../python/slite_maintenance.py', import.meta.url),
)
const CRAWLER_ROOT = fileURLToPath(
  new URL('../../../packages/noticepilot-knu-crawler/', import.meta.url),
)
let fixtureDirectory
let PACKAGE_ROOT

before(async () => {
  fixtureDirectory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-fixture-'))
  PACKAGE_ROOT = join(fixtureDirectory, 'foundation')
  buildSliteFoundation({ python: PYTHON, sourceRoot: CRAWLER_ROOT, destinationRoot: PACKAGE_ROOT })
})

after(async () => {
  if (fixtureDirectory) await rm(fixtureDirectory, { recursive: true, force: true })
})

function runMaintenance(args) {
  const foundationArgs = args.includes('--foundation-root') ? [] : ['--foundation-root', PACKAGE_ROOT]
  return spawnSync(PYTHON, ['-B', MAINTENANCE_PATH, ...args, ...foundationArgs], { encoding: 'utf8' })
}

function runPython(code, args) {
  return spawnSync(PYTHON, ['-B', '-c', code, ...args], { encoding: 'utf8' })
}

function adminHeaders() {
  return {
    authorization: `Bearer ${ADMIN_KEY}`,
    'content-type': 'application/json',
  }
}

async function startTestServer(app) {
  const server = await new Promise((resolve, reject) => {
    const candidate = app.listen(0, '127.0.0.1')
    candidate.once('error', reject)
    candidate.once('listening', () => resolve(candidate))
  })
  const address = server.address()
  assert(address && typeof address !== 'string')
  return {
    baseUrl: `http://127.0.0.1:${address.port}`,
    async close() {
      await new Promise((resolve, reject) => server.close((error) => (error ? reject(error) : resolve())))
      await app.locals.closeApplication()
    },
  }
}

const MATERIALIZE_DYNAMIC_SNAPSHOT = `
import json
import sys
from copy import deepcopy
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from noticepilot_feed_builder import DeterministicFeedBuilder, FeedBuildOutput, load_default_profile_collection, load_feed_source_context
from noticepilot_feed_eligibility import build_eligibility_input_views, load_feed_eligibility_policy
from noticepilot_feed_snapshot import materialize_feed_snapshot
from noticepilot_subscription_profile import load_canonical_board_map

board_map = load_canonical_board_map(root / "configs/knu_board_registry.v0.2.json")
policy = load_feed_eligibility_policy(root / "configs/noticepilot_feed_eligibility_policy.v0.2.json")
_, profiles = load_default_profile_collection(
    root / "configs/noticepilot_default_subscription_profiles.v0.1.json",
    canonical_board_map=board_map,
)
profile = next(row for row in profiles if row["profileId"] == "subprof_9baaae14deb3460fa31777d362507cbc")
builder = DeterministicFeedBuilder(
    policy=policy,
    canonical_board_map=board_map,
    source_context=load_feed_source_context(root),
)
original = builder.build(profile, build_eligibility_input_views(root))
result = deepcopy(original.result)
moved = result["includedEventIds"].pop()
result["excludedEventIds"].append(moved)
result["includedEventCount"] -= 1
result["excludedEventCount"] += 1
decisions = [deepcopy(row) for row in original.decisions]
decision = next(row for row in decisions if row["calendarEventId"] == moved)
decision["eligible"] = False
decision["primaryReasonCode"] = "source_board_or_notice_type_mismatch"
decision["reasonCodes"] = ["source_board_or_notice_type_mismatch"]
result["primaryReasonCounts"]["eligible_all_dimensions_matched"] -= 1
result["primaryReasonCounts"]["source_board_or_notice_type_mismatch"] += 1
snapshot = materialize_feed_snapshot(
    profile=profile,
    build_output=FeedBuildOutput(result=result, decisions=tuple(decisions)),
    generated_at="2026-07-21T12:00:00+09:00",
    canonical_board_map=board_map,
)
(root / "snapshots/s28-v1/internal_dynamic.snapshot.json").write_text(
    json.dumps(snapshot, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8"
)
job_snapshot = json.loads((root / "snapshots/s28-v1/job_application.snapshot.json").read_text(encoding="utf-8"))
print(json.dumps({"dynamicSnapshotId": snapshot["snapshotId"], "jobSnapshotId": job_snapshot["snapshotId"]}))
`

const MUTATE_SNAPSHOT = `
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
snapshot = json.loads(path.read_text(encoding="utf-8"))
snapshot["snapshotHash"] = "0" * 64
path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
`

const MUTATE_PROFILE_REVISION = `
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
snapshot = json.loads(path.read_text(encoding="utf-8"))
snapshot["profile"]["profileRevision"] = 2
path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
`

const COMPARE_FOUNDATION_BUNDLES = `
import json
import sys
from pathlib import Path

def manifest(root):
    sys.path.insert(0, str(root))
    from noticepilot_postgres_persistence import build_foundation_bootstrap_bundle
    return build_foundation_bootstrap_bundle(root).to_manifest()

source = manifest(Path(sys.argv[1]))
fixture = manifest(Path(sys.argv[2]))
print(json.dumps({"source": source, "fixture": fixture}, sort_keys=True))
`

test('S-Lite test foundation is a bounded isolated copy with production bootstrap parity', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-foundation-'))
  const fixtureRoot = join(directory, 'foundation')
  t.after(() => rm(directory, { recursive: true, force: true }))

  const { fileCount } = await materializeSliteFoundationFixture({
    sourceRoot: PACKAGE_ROOT,
    destinationRoot: fixtureRoot,
  })
  assert.ok(fileCount > 0)
  assert.ok(fileCount <= 100, `fixture copied ${fileCount} files`)

  const comparison = runPython(COMPARE_FOUNDATION_BUNDLES, [PACKAGE_ROOT, fixtureRoot])
  assert.equal(comparison.status, 0, comparison.stderr)
  const { source, fixture } = JSON.parse(comparison.stdout)
  assert.deepEqual(fixture, source)

  const fixtureManifest = join(fixtureRoot, 'registry/s27c-v1/manifest.json')
  const sourceManifest = join(PACKAGE_ROOT, 'registry/s27c-v1/manifest.json')
  const sourceBefore = await readFile(sourceManifest)
  await writeFile(fixtureManifest, '{}\n')
  assert.deepEqual(await readFile(sourceManifest), sourceBefore)
})

test(
  'SL-D01 offline activation changes one durable capability to a validated dynamic snapshot',
  { timeout: 180_000 },
  async (t) => {
    const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-dynamic-'))
    const databasePath = join(directory, 'slite.sqlite3')
    const dynamicRoot = join(directory, 'dynamic-foundation')
    const invalidRoot = join(directory, 'invalid-foundation')
    const incompatibleRoot = join(directory, 'incompatible-foundation')
    const emptyDatabasePath = join(directory, 'empty.sqlite3')
    t.after(() => rm(directory, { recursive: true, force: true }))
    await materializeSliteFoundationFixture({
      sourceRoot: PACKAGE_ROOT,
      destinationRoot: dynamicRoot,
    })
    const fixture = runPython(MATERIALIZE_DYNAMIC_SNAPSHOT, [dynamicRoot])
    assert.equal(fixture.status, 0, fixture.stderr)
    const { dynamicSnapshotId, jobSnapshotId } = JSON.parse(fixture.stdout)

    const emptyBootstrap = runMaintenance(['bootstrap', '--database-path', emptyDatabasePath])
    assert.equal(emptyBootstrap.status, 0, emptyBootstrap.stderr)
    const ambiguous = await startTestServer(createApp({
      sliteFeedEnabled: true,
      sliteFeedAdminKey: ADMIN_KEY,
      sliteFeedDatabasePath: emptyDatabasePath,
      sliteFeedFoundationRoot: dynamicRoot,
    }))
    assert.equal((await fetch(`${ambiguous.baseUrl}/api/subscription-feeds/slite/readiness`)).status, 503)
    await ambiguous.close()

    const bootstrap = runMaintenance(['bootstrap', '--database-path', databasePath])
    assert.equal(bootstrap.status, 0, bootstrap.stderr)
    const baseOptions = {
      sliteFeedEnabled: true,
      sliteFeedAdminKey: ADMIN_KEY,
      sliteFeedDatabasePath: databasePath,
      sliteFeedFoundationRoot: PACKAGE_ROOT,
    }
    const first = await startTestServer(createApp(baseOptions))
    const provisioned = await fetch(`${first.baseUrl}/api/subscription-feeds/slite`, {
      method: 'POST',
      headers: adminHeaders(),
      body: '{}',
    })
    assert.equal(provisioned.status, 201)
    const issued = await provisioned.json()
    const initial = await fetch(`${first.baseUrl}${issued.subscriptionPath}`)
    assert.equal(initial.status, 200)
    const etagA = initial.headers.get('etag')
    const icsA = await initial.text()
    assert.equal((icsA.match(/^BEGIN:VEVENT\r?$/gm) || []).length, 2)
    await first.close()

    const beforeFailure = await readFile(databasePath)
    for (const snapshotId of ['feedsnap_00000000000000000000000000000000', jobSnapshotId]) {
      const failed = runMaintenance([
        'activate-snapshot',
        '--database-path', databasePath,
        '--foundation-root', dynamicRoot,
        '--snapshot-id', snapshotId,
        '--offline',
      ])
      assert.notEqual(failed.status, 0)
      assert.equal(failed.stdout, '')
      assert.equal(failed.stderr, 'S-Lite maintenance failed.\n')
      assert.deepEqual(await readFile(databasePath), beforeFailure)
    }

    const activated = runMaintenance([
      'activate-snapshot',
      '--database-path', databasePath,
      '--foundation-root', dynamicRoot,
      '--snapshot-id', dynamicSnapshotId,
      '--offline',
    ])
    assert.equal(activated.status, 0, activated.stderr)
    assert.equal(activated.stdout, '{"status":"snapshot_activated"}\n')
    assert.equal(activated.stderr, '')
    const afterActivation = await readFile(databasePath)
    const idempotent = runMaintenance([
      'activate-snapshot',
      '--database-path', databasePath,
      '--foundation-root', dynamicRoot,
      '--snapshot-id', dynamicSnapshotId,
      '--offline',
    ])
    assert.equal(idempotent.status, 0, idempotent.stderr)
    assert.equal(idempotent.stdout, '{"status":"snapshot_activated"}\n')
    assert.deepEqual(await readFile(databasePath), afterActivation)

    const dynamicOptions = { ...baseOptions, sliteFeedFoundationRoot: dynamicRoot }
    const second = await startTestServer(createApp(dynamicOptions))
    const readiness = await fetch(`${second.baseUrl}/api/subscription-feeds/slite/readiness`)
    assert.equal(readiness.status, 200)
    assert.deepEqual(await readiness.json(), { status: 'ready' })
    const updated = await fetch(`${second.baseUrl}${issued.subscriptionPath}`)
    assert.equal(updated.status, 200)
    const etagB = updated.headers.get('etag')
    const icsB = await updated.text()
    assert.notEqual(etagB, etagA)
    assert.equal((icsB.match(/^BEGIN:VEVENT\r?$/gm) || []).length, 1)
    assert.notEqual(icsB, icsA)
    const status = await fetch(`${second.baseUrl}/api/subscription-feeds/slite`, {
      headers: { authorization: `Bearer ${ADMIN_KEY}` },
    })
    const statusDto = await status.json()
    assert.equal(status.status, 200)
    assert.equal(statusDto.feedId, issued.feedId)
    assert.equal(statusDto.tokenFingerprint, issued.tokenFingerprint)
    assert.equal((await fetch(`${second.baseUrl}${issued.subscriptionPath}`, {
      headers: { 'if-none-match': etagB },
    })).status, 304)
    assert.equal((await fetch(`${second.baseUrl}${issued.subscriptionPath}`, {
      headers: { 'if-none-match': etagA },
    })).status, 200)
    await second.close()

    const third = await startTestServer(createApp(dynamicOptions))
    const restarted = await fetch(`${third.baseUrl}${issued.subscriptionPath}`)
    assert.equal(restarted.status, 200)
    assert.equal(restarted.headers.get('etag'), etagB)
    await third.close()

    await materializeSliteFoundationFixture({
      sourceRoot: PACKAGE_ROOT,
      destinationRoot: invalidRoot,
    })
    const corruptSnapshot = join(invalidRoot, 'snapshots/s28-v1/internal_dynamic.snapshot.json')
    await copyFile(
      join(dynamicRoot, 'snapshots/s28-v1/internal_dynamic.snapshot.json'),
      corruptSnapshot,
    )
    assert.equal(runPython(MUTATE_SNAPSHOT, [corruptSnapshot]).status, 0)
    const beforeInvalid = await readFile(databasePath)
    const invalid = runMaintenance([
      'activate-snapshot',
      '--database-path', databasePath,
      '--foundation-root', invalidRoot,
      '--snapshot-id', dynamicSnapshotId,
      '--offline',
    ])
    assert.notEqual(invalid.status, 0)
    assert.equal(invalid.stdout, '')
    assert.equal(invalid.stderr, 'S-Lite maintenance failed.\n')
    assert.deepEqual(await readFile(databasePath), beforeInvalid)

    await materializeSliteFoundationFixture({
      sourceRoot: PACKAGE_ROOT,
      destinationRoot: incompatibleRoot,
    })
    const incompatibleSnapshot = join(incompatibleRoot, 'snapshots/s28-v1/internal_dynamic.snapshot.json')
    await copyFile(
      join(dynamicRoot, 'snapshots/s28-v1/internal_dynamic.snapshot.json'),
      incompatibleSnapshot,
    )
    assert.equal(runPython(MUTATE_PROFILE_REVISION, [incompatibleSnapshot]).status, 0)
    const incompatibleRevision = runMaintenance([
      'activate-snapshot',
      '--database-path', databasePath,
      '--foundation-root', incompatibleRoot,
      '--snapshot-id', dynamicSnapshotId,
      '--offline',
    ])
    assert.notEqual(incompatibleRevision.status, 0)
    assert.equal(incompatibleRevision.stdout, '')
    assert.equal(incompatibleRevision.stderr, 'S-Lite maintenance failed.\n')
    assert.deepEqual(await readFile(databasePath), beforeInvalid)
  },
)
