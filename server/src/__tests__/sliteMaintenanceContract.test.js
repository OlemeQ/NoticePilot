import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import {
  chmod,
  copyFile,
  link,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  rm,
  stat,
  writeFile,
} from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { after, before, test } from 'node:test'
import { buildSliteFoundation } from './support/sliteFoundationFixture.js'

const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const MAINTENANCE_PATH = fileURLToPath(
  new URL('../../python/slite_maintenance.py', import.meta.url),
)
const PYTHON_DIRECTORY = fileURLToPath(new URL('../../python/', import.meta.url))
const CRAWLER_ROOT = fileURLToPath(
  new URL('../../../packages/noticepilot-knu-crawler/', import.meta.url),
)
let fixtureDirectory
let FOUNDATION_ROOT

before(async () => {
  fixtureDirectory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-fixture-'))
  FOUNDATION_ROOT = join(fixtureDirectory, 'foundation')
  buildSliteFoundation({ python: PYTHON, sourceRoot: CRAWLER_ROOT, destinationRoot: FOUNDATION_ROOT })
})

after(async () => {
  if (fixtureDirectory) await rm(fixtureDirectory, { recursive: true, force: true })
})

function runMaintenance(args) {
  const foundationArgs = args.includes('--foundation-root') ? [] : ['--foundation-root', FOUNDATION_ROOT]
  return spawnSync(PYTHON, ['-B', MAINTENANCE_PATH, ...args, ...foundationArgs], {
    encoding: 'utf8',
  })
}

function runPython(code, args = []) {
  return spawnSync(PYTHON, ['-B', '-c', code, ...args], { encoding: 'utf8' })
}

function assertMaintenanceFailure(result) {
  assert.notEqual(result.status, 0)
  assert.equal(result.stdout, '')
  assert.equal(result.stderr, 'S-Lite maintenance failed.\n')
}

function bootstrap(databasePath) {
  const result = runMaintenance(['bootstrap', '--database-path', databasePath])
  assert.equal(result.status, 0, result.stderr)
  assert.equal(result.stdout, '{"status":"bootstrapped"}\n')
  assert.equal(result.stderr, '')
}

async function assertNoTemporaryArtifacts(parents) {
  for (const parent of parents) {
    const entries = await readdir(parent)
    assert.equal(entries.some((entry) => entry.endsWith('.tmp')), false)
  }
}

const PROVISION = `
import json
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from slite_feed_bridge import SliteFeedBridge

foundation = Path(sys.argv[2])
database = Path(sys.argv[3])
tokens_path = Path(sys.argv[4])
bridge = SliteFeedBridge(foundation, database)
try:
    issued = bridge.provision({})
    token = issued["subscriptionPath"].split("/")[-1][:-4]
    if bridge.render({"token": token, "ifNoneMatch": None})["statusCode"] != 200:
        raise RuntimeError("capability unavailable")
    tokens_path.write_text(json.dumps({"before": token}))
    tokens_path.chmod(0o600)
finally:
    bridge.close()
print(json.dumps({"status": "provisioned"}))
`

const ONLINE_BACKUP = `
import json
import sqlite3
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from slite_maintenance import backup

foundation = Path(sys.argv[2])
database = Path(sys.argv[3])
backup_path = Path(sys.argv[4])
measured_path = foundation.resolve() / "baseline/layered-s26-v1/candidates/notice-candidate-documents.jsonl"
original_read_text = Path.read_text
foundation_loads = 0

def measured_read_text(self, *args, **kwargs):
    global foundation_loads
    if self == measured_path:
        foundation_loads += 1
    return original_read_text(self, *args, **kwargs)

Path.read_text = measured_read_text
connection = sqlite3.connect(database)
try:
    connection.execute("BEGIN")
    connection.execute("SELECT COUNT(*) FROM slite_feed").fetchone()
    backup(database, backup_path, foundation)
finally:
    connection.close()
    Path.read_text = original_read_text
print(json.dumps({"status": "online_backup_verified", "foundationLoads": foundation_loads}))
`

const ROTATE = `
import json
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from slite_feed_bridge import SliteFeedBridge

foundation = Path(sys.argv[2])
database = Path(sys.argv[3])
tokens_path = Path(sys.argv[4])

def available(bridge, token):
    try:
        return bridge.render({"token": token, "ifNoneMatch": None})["statusCode"] == 200
    except Exception:
        return False

tokens = json.loads(tokens_path.read_text())
bridge = SliteFeedBridge(foundation, database)
try:
    issued = bridge.rotate({})
    after = issued["subscriptionPath"].split("/")[-1][:-4]
    if available(bridge, tokens["before"]) or not available(bridge, after):
        raise RuntimeError("rotation capability contract failed")
    tokens["after"] = after
    tokens_path.write_text(json.dumps(tokens))
    tokens_path.chmod(0o600)
finally:
    bridge.close()
print(json.dumps({"status": "rotated"}))
`

const ASSERT_RESTORED_CAPABILITY = `
import json
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from slite_feed_bridge import SliteFeedBridge

foundation = Path(sys.argv[2])
database = Path(sys.argv[3])
tokens = json.loads(Path(sys.argv[4]).read_text())

def available(bridge, token):
    try:
        return bridge.render({"token": token, "ifNoneMatch": None})["statusCode"] == 200
    except Exception:
        return False

bridge = SliteFeedBridge(foundation, database)
try:
    if not available(bridge, tokens["before"]) or available(bridge, tokens["after"]):
        raise RuntimeError("restored capability contract failed")
finally:
    bridge.close()
print(json.dumps({"status": "capability_round_trip_verified"}))
`

const MUTATE_INCOMPATIBLE = `
import sqlite3
import sys
connection = sqlite3.connect(sys.argv[1])
connection.execute("UPDATE slite_feed SET current_snapshot_id = 'incompatible'")
connection.commit()
connection.close()
`

const CREATE_UNKNOWN_SCHEMA = `
import sqlite3
import sys
connection = sqlite3.connect(sys.argv[1])
connection.execute("CREATE TABLE unexpected_table (id INTEGER PRIMARY KEY)")
connection.commit()
connection.close()
`

test('SL-M01 maintenance backup and offline restore are validated, atomic, and capability-safe', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'noticepilot-slite-maintenance-'))
  const databaseParent = join(directory, 'database')
  const backupParent = join(directory, 'backup')
  const databasePath = join(databaseParent, 'slite.sqlite3')
  const backupPath = join(backupParent, 'slite.backup.sqlite3')
  const missingTarget = join(databaseParent, 'restored.sqlite3')
  const tokensPath = join(directory, 'capabilities.json')
  t.after(() => rm(directory, { recursive: true, force: true }))

  await mkdir(databaseParent, { mode: 0o700 })
  await mkdir(backupParent, { mode: 0o700 })
  bootstrap(databasePath)

  const provisioned = runPython(PROVISION, [
    PYTHON_DIRECTORY,
    FOUNDATION_ROOT,
    databasePath,
    tokensPath,
  ])
  assert.equal(provisioned.status, 0, provisioned.stderr)
  assert.equal(provisioned.stdout, '{"status": "provisioned"}\n')

  const onlineBackup = runPython(ONLINE_BACKUP, [
    PYTHON_DIRECTORY,
    FOUNDATION_ROOT,
    databasePath,
    backupPath,
  ])
  assert.equal(onlineBackup.status, 0, onlineBackup.stderr)
  assert.equal(
    onlineBackup.stdout,
    '{"status": "online_backup_verified", "foundationLoads": 1}\n',
  )

  const backup = runMaintenance([
    'backup',
    '--database-path',
    databasePath,
    '--backup-path',
    backupPath,
  ])
  assert.equal(backup.status, 0, backup.stderr)
  assert.equal(backup.stdout, '{"status":"backed_up"}\n')
  assert.equal(backup.stderr, '')
  assert.equal((await stat(backupPath)).mode & 0o077, 0)

  const rotated = runPython(ROTATE, [
    PYTHON_DIRECTORY,
    FOUNDATION_ROOT,
    databasePath,
    tokensPath,
  ])
  assert.equal(rotated.status, 0, rotated.stderr)
  assert.equal(rotated.stdout, '{"status": "rotated"}\n')

  const targetBeforeFailedRestore = await readFile(databasePath)
  const corruptPath = join(backupParent, 'corrupt.sqlite3')
  const schemaPath = join(backupParent, 'unknown-schema.sqlite3')
  const incompatiblePath = join(backupParent, 'incompatible.sqlite3')
  await writeFile(corruptPath, 'not a sqlite database', { mode: 0o600 })
  await writeFile(schemaPath, '', { mode: 0o600 })
  assert.equal(runPython(CREATE_UNKNOWN_SCHEMA, [schemaPath]).status, 0)
  await copyFile(backupPath, incompatiblePath)
  await chmod(incompatiblePath, 0o600)
  assert.equal(runPython(MUTATE_INCOMPATIBLE, [incompatiblePath]).status, 0)

  const savedBackup = await readFile(backupPath)
  for (const invalidSource of [corruptPath, schemaPath, incompatiblePath]) {
    const failedBackup = runMaintenance([
      'backup',
      '--database-path',
      invalidSource,
      '--backup-path',
      backupPath,
    ])
    assertMaintenanceFailure(failedBackup)
    assert.deepEqual(await readFile(backupPath), savedBackup)
  }

  for (const invalidBackup of [corruptPath, schemaPath, incompatiblePath]) {
    const failedRestore = runMaintenance([
      'restore',
      '--database-path',
      databasePath,
      '--backup-path',
      invalidBackup,
      '--offline',
    ])
    assertMaintenanceFailure(failedRestore)
    assert.deepEqual(await readFile(databasePath), targetBeforeFailedRestore)
  }

  const restoreWithoutOffline = runMaintenance([
    'restore',
    '--database-path',
    databasePath,
    '--backup-path',
    backupPath,
  ])
  assertMaintenanceFailure(restoreWithoutOffline)
  assert.deepEqual(await readFile(databasePath), targetBeforeFailedRestore)

  const restored = runMaintenance([
    'restore',
    '--database-path',
    databasePath,
    '--backup-path',
    backupPath,
    '--offline',
  ])
  assert.equal(restored.status, 0, restored.stderr)
  assert.equal(restored.stdout, '{"status":"restored"}\n')
  assert.equal(restored.stderr, '')
  assert.equal((await stat(databasePath)).mode & 0o077, 0)

  const verified = runPython(ASSERT_RESTORED_CAPABILITY, [
    PYTHON_DIRECTORY,
    FOUNDATION_ROOT,
    databasePath,
    tokensPath,
  ])
  assert.equal(verified.status, 0, verified.stderr)
  assert.equal(verified.stdout, '{"status": "capability_round_trip_verified"}\n')

  const restoreMissingTarget = runMaintenance([
    'restore',
    '--database-path',
    missingTarget,
    '--backup-path',
    backupPath,
    '--offline',
  ])
  assert.equal(restoreMissingTarget.status, 0, restoreMissingTarget.stderr)
  assert.equal(restoreMissingTarget.stdout, '{"status":"restored"}\n')
  assert.equal((await stat(missingTarget)).mode & 0o077, 0)

  const collisionAlias = join(backupParent, 'same-file.sqlite3')
  await link(databasePath, collisionAlias)
  const databaseBeforeCollisions = await readFile(databasePath)
  for (const collision of [
    ['backup', databasePath, databasePath],
    ['backup', databasePath, collisionAlias],
    ['restore', databasePath, databasePath],
    ['restore', databasePath, collisionAlias],
  ]) {
    const [command, database, backup] = collision
    const argumentsForCommand = [
      command,
      '--database-path',
      database,
      '--backup-path',
      backup,
    ]
    if (command === 'restore') argumentsForCommand.push('--offline')
    assertMaintenanceFailure(runMaintenance(argumentsForCommand))
    assert.deepEqual(await readFile(databasePath), databaseBeforeCollisions)
    await assertNoTemporaryArtifacts([databaseParent, backupParent])
  }

  const badSource = join(databaseParent, 'bad-source.sqlite3')
  await writeFile(badSource, 'not a sqlite database', { mode: 0o600 })
  const failedBackup = runMaintenance([
    'backup',
    '--database-path',
    badSource,
    '--backup-path',
    backupPath,
  ])
  assertMaintenanceFailure(failedBackup)
  assert.deepEqual(await readFile(backupPath), savedBackup)

  await assertNoTemporaryArtifacts([databaseParent, backupParent])
})
