import { createHash } from 'node:crypto'
import { lstatSync, readFileSync } from 'node:fs'
import { isAbsolute } from 'node:path'
import { fileURLToPath } from 'node:url'
import { TextDecoder } from 'node:util'


const CONFIG_SCHEMA_VERSION = 'noticepilot.publishedNoticePersonalCalendarConfig.v0.2'
const MAX_CONFIG_BYTES = 64 * 1024
const BOARD_ID = /^(?:[0-9]+|biz-community-notice)$/u
const UTF8_DECODER = new TextDecoder('utf-8', { fatal: true })
const CONFIG_KEYS = new Set([
  'schemaVersion',
  'institutionId',
  'profile',
  'boards',
  'excludedCanonicalBoardIds',
  'rejectedAliasBoardIds',
  'campusPolicy',
  'deduplication',
  'collection',
])
const LOADED_CONFIGS = new WeakSet()


export class PublishedNoticePersonalCalendarConfigError extends TypeError {
  constructor() {
    super('published-notice personal calendar config is invalid')
    this.code = 'config_invalid'
  }
}

function fail() {
  throw new PublishedNoticePersonalCalendarConfigError()
}

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function exactRecord(value, keys) {
  if (
    !isRecord(value) ||
    Object.keys(value).length !== keys.size ||
    !Object.keys(value).every((key) => keys.has(key))
  ) fail()
  return value
}

function validString(value) {
  if (
    typeof value !== 'string' ||
    value.length === 0 ||
    value !== value.trim() ||
    value !== value.normalize('NFC') ||
    /\p{Cc}/u.test(value)
  ) fail()
  return value
}

function boardId(value) {
  const result = validString(value)
  if (!BOARD_ID.test(result)) fail()
  return result
}

function positiveInteger(value) {
  if (!Number.isSafeInteger(value) || value <= 0) fail()
  return value
}

function uniqueStrings(value, { boardIds = false } = {}) {
  if (!Array.isArray(value) || value.length === 0) fail()
  const validator = boardIds ? boardId : validString
  const result = value.map((item) => validator(item))
  if (new Set(result).size !== result.length) fail()
  return result
}

function readJson(path) {
  try {
    if (typeof path !== 'string' || !isAbsolute(path)) fail()
    const item = lstatSync(path)
    if (item.isSymbolicLink() || !item.isFile()) fail()
    const raw = readFileSync(path)
    if (raw.length === 0 || raw.length > MAX_CONFIG_BYTES) fail()
    return JSON.parse(UTF8_DECODER.decode(raw))
  } catch (error) {
    if (error instanceof PublishedNoticePersonalCalendarConfigError) throw error
    fail()
  }
}

function registryBoards(value) {
  if (!Array.isArray(value) || value.length === 0) fail()
  const result = new Map()
  for (const item of value) {
    if (!isRecord(item)) fail()
    const identity = boardId(item.boardId)
    if (result.has(identity) || typeof item.canonical !== 'boolean') fail()
    if (!Array.isArray(item.aliasBoardIds)) fail()
    const aliases = item.aliasBoardIds.map((alias) => boardId(alias))
    if (new Set(aliases).size !== aliases.length) fail()
    result.set(identity, item)
  }
  return result
}

function graphHasCycle(edges) {
  const graph = new Map()
  for (const [preferred, suppressed] of edges) {
    const values = graph.get(preferred) || new Set()
    values.add(suppressed)
    graph.set(preferred, values)
  }
  const visiting = new Set()
  const visited = new Set()
  function visit(node) {
    if (visiting.has(node)) return true
    if (visited.has(node)) return false
    visiting.add(node)
    if ([...(graph.get(node) || [])].some((neighbor) => visit(neighbor))) return true
    visiting.delete(node)
    visited.add(node)
    return false
  }
  return [...graph.keys()].some((node) => visit(node))
}

function sortedValue(value) {
  if (Array.isArray(value)) return value.map((item) => sortedValue(item))
  if (!isRecord(value)) return value
  return Object.fromEntries(
    Object.keys(value)
      .sort()
      .map((key) => [key, sortedValue(value[key])]),
  )
}

function canonicalBytes(value) {
  return Buffer.from(JSON.stringify(sortedValue(value)), 'utf8')
}

function deepFreeze(value) {
  if (value !== null && typeof value === 'object' && !Object.isFrozen(value)) {
    for (const child of Object.values(value)) deepFreeze(child)
    Object.freeze(value)
  }
  return value
}

export function loadPublishedNoticePersonalCalendarConfig(options) {
  const input = exactRecord(options, new Set(['configPath', 'boardRegistryPath']))
  const raw = exactRecord(readJson(input.configPath), CONFIG_KEYS)
  if (raw.schemaVersion !== CONFIG_SCHEMA_VERSION) fail()
  const institutionId = validString(raw.institutionId)

  const profile = exactRecord(raw.profile, new Set(['calendarName', 'timezone']))
  const calendarName = validString(profile.calendarName)
  const timezone = validString(profile.timezone)

  if (!Array.isArray(raw.boards) || raw.boards.length === 0) fail()
  const boards = raw.boards.map((value) => {
    const item = exactRecord(value, new Set(['boardId', 'displayLabel']))
    return {
      boardId: boardId(item.boardId),
      displayLabel: validString(item.displayLabel),
    }
  })
  const canonicalBoardIds = boards.map((item) => item.boardId)
  if (new Set(canonicalBoardIds).size !== canonicalBoardIds.length) fail()

  const excluded = uniqueStrings(raw.excludedCanonicalBoardIds, { boardIds: true })
  const rejectedAliases = uniqueStrings(raw.rejectedAliasBoardIds, { boardIds: true })
  const configured = new Set(canonicalBoardIds)
  if (
    excluded.some((value) => configured.has(value) || rejectedAliases.includes(value)) ||
    rejectedAliases.some((value) => configured.has(value))
  ) fail()

  const registry = registryBoards(readJson(input.boardRegistryPath))
  if (canonicalBoardIds.some((value) => registry.get(value)?.canonical !== true)) fail()
  if (excluded.some((value) => registry.get(value)?.canonical !== true)) fail()
  for (const value of canonicalBoardIds) validString(registry.get(value).category)
  const configuredAliases = new Set(
    canonicalBoardIds.flatMap((value) => registry.get(value).aliasBoardIds),
  )
  if (rejectedAliases.some((value) => !configuredAliases.has(value))) fail()

  const campus = exactRecord(
    raw.campusPolicy,
    new Set(['selectedCampuses', 'includeAll', 'includeUnknown']),
  )
  const selectedCampuses = uniqueStrings(campus.selectedCampuses)
  if (typeof campus.includeAll !== 'boolean' || typeof campus.includeUnknown !== 'boolean') fail()

  const deduplication = exactRecord(
    raw.deduplication,
    new Set(['leadingSourceLabels', 'precedence']),
  )
  const leadingSourceLabels = uniqueStrings(deduplication.leadingSourceLabels)
  if (!Array.isArray(deduplication.precedence) || deduplication.precedence.length === 0) fail()
  const precedence = deduplication.precedence.map((value) => {
    const item = exactRecord(
      value,
      new Set(['preferredBoardId', 'suppressedBoardId']),
    )
    const edge = [boardId(item.preferredBoardId), boardId(item.suppressedBoardId)]
    if (edge[0] === edge[1] || !configured.has(edge[0]) || !configured.has(edge[1])) fail()
    return edge
  })
  if (
    new Set(precedence.map((edge) => edge.join('\0'))).size !== precedence.length ||
    graphHasCycle(precedence)
  ) fail()

  const collection = exactRecord(
    raw.collection,
    new Set([
      'pageSize',
      'frontierWindowSize',
      'maximumUniqueNotices',
      'maximumPinnedNotices',
      'maximumPhysicalRequestsPerBoard',
      'connectTimeoutSeconds',
      'readTimeoutSeconds',
      'refresh',
    ]),
  )
  positiveInteger(collection.pageSize)
  positiveInteger(collection.frontierWindowSize)
  positiveInteger(collection.maximumUniqueNotices)
  positiveInteger(collection.maximumPinnedNotices)
  const perBoardLimit = positiveInteger(collection.maximumPhysicalRequestsPerBoard)
  positiveInteger(collection.connectTimeoutSeconds)
  positiveInteger(collection.readTimeoutSeconds)
  const refresh = exactRecord(
    collection.refresh,
    new Set(['maximumPages', 'maximumRunPhysicalRequests', 'deadlineSeconds']),
  )
  positiveInteger(refresh.maximumPages)
  const refreshRunLimit = positiveInteger(refresh.maximumRunPhysicalRequests)
  positiveInteger(refresh.deadlineSeconds)
  if (canonicalBoardIds.length * perBoardLimit !== refreshRunLimit) fail()

  const value = deepFreeze(raw)
  const encoded = canonicalBytes(value)
  const result = {
    value,
    schemaVersion: CONFIG_SCHEMA_VERSION,
    institutionId,
    calendarName,
    timezone,
    boards: value.boards,
    canonicalBoardIds: [...canonicalBoardIds],
    canonicalBoardOrdinal: Object.fromEntries(
      canonicalBoardIds.map((identity, index) => [identity, index]),
    ),
    refreshBoardIds: [...canonicalBoardIds],
    excludedCanonicalBoardIds: [...excluded],
    rejectedAliasBoardIds: [...rejectedAliases],
    selectedCampuses: [...selectedCampuses],
    includeAll: campus.includeAll,
    includeUnknown: campus.includeUnknown,
    leadingSourceLabels: [...leadingSourceLabels],
    deduplicationPrecedence: precedence.map(([preferredBoardId, suppressedBoardId]) => ({
      preferredBoardId,
      suppressedBoardId,
    })),
    collection: value.collection,
    canonicalSha256: createHash('sha256').update(encoded).digest('hex'),
  }
  deepFreeze(result)
  LOADED_CONFIGS.add(result)
  return result
}

export function canonicalPublishedNoticeConfigBytes(config) {
  if (!LOADED_CONFIGS.has(config)) fail()
  return canonicalBytes(config.value)
}

const DEFAULT_CONFIG_PATH = fileURLToPath(
  new URL('../../../packages/noticepilot-knu-crawler/configs/published_notice_personal_calendar.v0.2.json', import.meta.url),
)
const DEFAULT_BOARD_REGISTRY_PATH = fileURLToPath(
  new URL('../../../packages/noticepilot-knu-crawler/configs/knu_board_registry.v0.2.json', import.meta.url),
)

export const PUBLISHED_NOTICE_PERSONAL_CALENDAR_CONFIG =
  loadPublishedNoticePersonalCalendarConfig({
    configPath: DEFAULT_CONFIG_PATH,
    boardRegistryPath: DEFAULT_BOARD_REGISTRY_PATH,
  })

export function isCanonicalPublishedNoticeBoardIds(
  value,
  config = PUBLISHED_NOTICE_PERSONAL_CALENDAR_CONFIG,
) {
  if (
    !LOADED_CONFIGS.has(config) ||
    !Array.isArray(value) ||
    value.length === 0 ||
    value.some((boardIdValue) => typeof boardIdValue !== 'string') ||
    new Set(value).size !== value.length
  ) {
    return false
  }
  const selected = new Set(value)
  const canonical = config.canonicalBoardIds.filter((boardIdValue) =>
    selected.has(boardIdValue),
  )
  return (
    canonical.length === value.length &&
    canonical.every((boardIdValue, index) => boardIdValue === value[index])
  )
}
