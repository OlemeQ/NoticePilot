import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'


const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
const CONFIG_PATH = join(
  ROOT,
  'packages/noticepilot-knu-crawler/configs/published_notice_personal_calendar.v0.2.json',
)
const REGISTRY_PATH = join(
  ROOT,
  'packages/noticepilot-knu-crawler/configs/knu_board_registry.v0.2.json',
)
const CONFORMANCE_MANIFEST_PATH = join(
  ROOT,
  'packages/noticepilot-knu-crawler/tests/fixtures/published_notice_personal_config_conformance/manifest.json',
)
const EXPECTED_CONFIG_SHA256 = 'c11703b9348c1614bd437a80f2c0c2dcbac6f13add794f26e16c7d2d92122325'

async function importLoader() {
  try {
    return await import('../config/publishedNoticePersonalCalendarConfig.js')
  } catch (error) {
    if (error?.code === 'ERR_MODULE_NOT_FOUND') return null
    throw error
  }
}

function parsed(path) {
  return JSON.parse(readFileSync(path, 'utf8'))
}

function v02Candidate() {
  return structuredClone(parsed(CONFIG_PATH))
}

function mutated(value, mutations) {
  const result = structuredClone(value)
  for (const mutation of mutations) {
    if (mutation.operation === 'removeBoardField') {
      const matches = result.filter((row) => row?.boardId === mutation.boardId)
      assert.equal(matches.length, 1)
      delete matches[0][mutation.field]
      continue
    }
    assert.ok(Array.isArray(mutation.path) && mutation.path.length > 0)
    let parent = result
    for (const segment of mutation.path.slice(0, -1)) parent = parent[segment]
    const key = mutation.path.at(-1)
    if (mutation.operation === 'add' || mutation.operation === 'replace') {
      parent[key] = structuredClone(mutation.value)
    } else if (mutation.operation === 'remove') {
      delete parent[key]
    } else if (mutation.operation === 'append') {
      parent[key].push(structuredClone(mutation.value))
    } else {
      assert.fail(`unsupported conformance mutation: ${mutation.operation}`)
    }
  }
  return result
}

test('PN-PERSONAL-CONFIG-RED loader module exists', async () => {
  assert.notEqual(
    await importLoader(),
    null,
    'publishedNoticePersonalCalendarConfig.js is missing',
  )
})

test('PN-PERSONAL-CONFIG-01A loads the exact bootstrap-free v0.2 shape', async (t) => {
  const module = await importLoader()
  if (module === null) return t.skip('loader is not implemented')
  const candidate = v02Candidate()
  const root = mkdtempSync(join(tmpdir(), 'noticepilot-personal-config-v02-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const configPath = join(root, 'config.json')
  writeFileSync(configPath, JSON.stringify(candidate), 'utf8')

  const config = module.loadPublishedNoticePersonalCalendarConfig({
    configPath,
    boardRegistryPath: REGISTRY_PATH,
  })

  assert.equal(config.schemaVersion, 'noticepilot.publishedNoticePersonalCalendarConfig.v0.2')
  assert.deepEqual(config.canonicalBoardIds, [
    '504', '715', '717', '719', '720', '721', 'biz-community-notice',
  ])
  assert.deepEqual(Object.keys(config.boards[0]).sort(), ['boardId', 'displayLabel'].sort())
  assert.equal('bootstrapBoardIds' in config, false)
  assert.equal('bootstrap' in config.collection, false)
  assert.deepEqual(config.refreshBoardIds, config.canonicalBoardIds)
})

test('PN-PERSONAL-CONFIG-01 loads exact product policy and canonical bytes', async (t) => {
  const module = await importLoader()
  if (module === null) return t.skip('loader is not implemented')
  const sourceBefore = readFileSync(CONFIG_PATH)

  const config = module.loadPublishedNoticePersonalCalendarConfig({
    configPath: CONFIG_PATH,
    boardRegistryPath: REGISTRY_PATH,
  })

  assert.deepEqual(config.canonicalBoardIds, [
    '504', '715', '717', '719', '720', '721', 'biz-community-notice',
  ])
  assert.equal('bootstrapBoardIds' in config, false)
  assert.deepEqual(config.refreshBoardIds, config.canonicalBoardIds)
  assert.deepEqual(config.canonicalBoardOrdinal, {
    504: 0,
    715: 1,
    717: 2,
    719: 3,
    720: 4,
    721: 5,
    'biz-community-notice': 6,
  })
  assert.deepEqual(config.excludedCanonicalBoardIds, ['716', '722', '723'])
  assert.deepEqual(config.rejectedAliasBoardIds, ['718', '750'])
  assert.equal(config.calendarName, 'NoticePilot Example Calendar')
  assert.equal(config.timezone, 'Asia/Seoul')
  assert.deepEqual(config.selectedCampuses, ['chuncheon', 'samcheok', 'dogye', 'gangneung_wonju'])
  assert.equal(config.includeAll, true)
  assert.equal(config.includeUnknown, false)
  assert.deepEqual(config.leadingSourceLabels, ['[일반공지]', '[행사안내]', '[장학공지]'])
  assert.deepEqual(config.deduplicationPrecedence, [
    { preferredBoardId: '715', suppressedBoardId: '504' },
    { preferredBoardId: '721', suppressedBoardId: '504' },
  ])
  assert.equal(config.collection.pageSize, 10)
  assert.equal(config.collection.frontierWindowSize, 3)
  assert.equal(config.collection.maximumUniqueNotices, 60)
  assert.equal(config.collection.maximumPinnedNotices, 128)
  assert.equal(config.collection.maximumPhysicalRequestsPerBoard, 8)
  assert.equal('bootstrap' in config.collection, false)
  assert.equal(config.collection.refresh.maximumPages, 2)
  assert.equal(config.collection.refresh.maximumRunPhysicalRequests, 56)
  assert.equal(config.collection.refresh.deadlineSeconds, 240)
  const encoded = module.canonicalPublishedNoticeConfigBytes(config)
  assert.equal(encoded.length, 1267)
  assert.equal(createHash('sha256').update(encoded).digest('hex'), EXPECTED_CONFIG_SHA256)
  assert.equal(config.canonicalSha256, EXPECTED_CONFIG_SHA256)
  assert.deepEqual(readFileSync(CONFIG_PATH), sourceBefore)
  assert.equal(Object.isFrozen(config), true)
  assert.equal(Object.isFrozen(config.canonicalBoardIds), true)
  assert.equal(Object.isFrozen(config.collection), true)
})

test('PN-PERSONAL-CONFIG-CONFORMANCE consumes shared semantic vectors', async (t) => {
  const module = await importLoader()
  if (module === null) return t.skip('loader is not implemented')
  const manifest = parsed(CONFORMANCE_MANIFEST_PATH)
  assert.equal(
    manifest.schemaVersion,
    'noticepilot.publishedNoticePersonalCalendarConfigConformance.v0.1',
  )
  const baseConfig = parsed(CONFIG_PATH)
  const baseRegistry = parsed(REGISTRY_PATH)
  const root = mkdtempSync(join(tmpdir(), 'noticepilot-personal-config-conformance-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))

  for (const vector of manifest.vectors) {
    await t.test(vector.id, () => {
      const configPath = join(root, `${vector.id}-config.json`)
      const boardRegistryPath = join(root, `${vector.id}-registry.json`)
      writeFileSync(
        configPath,
        JSON.stringify(mutated(baseConfig, vector.configMutations)),
        'utf8',
      )
      writeFileSync(
        boardRegistryPath,
        JSON.stringify(mutated(baseRegistry, vector.registryMutations)),
        'utf8',
      )

      if (vector.expected.accept) {
        const config = module.loadPublishedNoticePersonalCalendarConfig({
          configPath,
          boardRegistryPath,
        })
        const encoded = module.canonicalPublishedNoticeConfigBytes(config)
        assert.equal(encoded.length, vector.expected.canonicalByteLength)
        assert.equal(
          createHash('sha256').update(encoded).digest('hex'),
          vector.expected.canonicalSha256,
        )
        assert.equal(config.canonicalSha256, vector.expected.canonicalSha256)
      } else {
        assert.throws(
          () => module.loadPublishedNoticePersonalCalendarConfig({
            configPath,
            boardRegistryPath,
          }),
          (error) => error?.code === vector.expected.errorCode,
        )
      }
    })
  }
})

test('PN-PERSONAL-CONFIG-CONFORMANCE consumes shared board-selection vectors', async (t) => {
  const module = await importLoader()
  if (module === null) return t.skip('loader is not implemented')
  const manifest = parsed(CONFORMANCE_MANIFEST_PATH)

  for (const vector of manifest.boardSelectionVectors) {
    await t.test(vector.id, () => {
      assert.equal(
        module.isCanonicalPublishedNoticeBoardIds(vector.boardIds),
        vector.expected.accept,
      )
    })
  }
})

test('PN-PERSONAL-CONFIG-03 rejects symlinked config and registry paths', async (t) => {
  const module = await importLoader()
  if (module === null) return t.skip('loader is not implemented')
  const root = mkdtempSync(join(tmpdir(), 'noticepilot-personal-config-link-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const configLink = join(root, 'config.json')
  const registryLink = join(root, 'registry.json')
  symlinkSync(CONFIG_PATH, configLink)
  symlinkSync(REGISTRY_PATH, registryLink)

  for (const [configPath, boardRegistryPath] of [
    [configLink, REGISTRY_PATH],
    [CONFIG_PATH, registryLink],
  ]) {
    assert.throws(
      () => module.loadPublishedNoticePersonalCalendarConfig({
        configPath,
        boardRegistryPath,
      }),
      (error) => error?.code === 'config_invalid',
    )
  }
})

test('PN-PERSONAL-CONFIG-04 rejects non-UTF-8 configuration bytes', async (t) => {
  const module = await importLoader()
  if (module === null) return t.skip('loader is not implemented')
  const root = mkdtempSync(join(tmpdir(), 'noticepilot-personal-config-utf8-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const configPath = join(root, 'config.json')
  const invalid = readFileSync(CONFIG_PATH)
  const timezone = invalid.indexOf(Buffer.from('Asia/Seoul', 'utf8'))
  assert.notEqual(timezone, -1)
  invalid[timezone] = 0xff
  writeFileSync(configPath, invalid)

  assert.throws(
    () => module.loadPublishedNoticePersonalCalendarConfig({
      configPath,
      boardRegistryPath: REGISTRY_PATH,
    }),
    (error) => error?.code === 'config_invalid',
  )
})
