import { spawnSync } from 'node:child_process'
import { constants } from 'node:fs'
import { copyFile, mkdir, readdir } from 'node:fs/promises'
import { dirname, join } from 'node:path'

const FOUNDATION_DATA_FILES = Object.freeze([
  'baseline/layered-s26-v1/candidates/notice-candidate-documents.jsonl',
  'baseline/layered-s26-v1/candidates/layered-candidates.jsonl',
  'configs/knu_board_registry.v0.2.json',
  'configs/noticepilot_default_subscription_profiles.v0.1.json',
  'configs/noticepilot_feed_eligibility_policy.v0.2.json',
  'derived/mvp-policy-v0.1/decisions/notices.jsonl',
  'projection/s27d-v1/active-calendar-event-projections.jsonl',
  'projection/s27d-v1/manifest.json',
  'registry/s27c-v1/calendar-event-revisions.jsonl',
  'registry/s27c-v1/calendar-event-source-links.jsonl',
  'registry/s27c-v1/calendar-events.jsonl',
  'registry/s27c-v1/candidate-event-assignments.jsonl',
  'registry/s27c-v1/manifest.json',
  'registry/s27c-v1/relation-decisions.jsonl',
  'snapshots/s28-v1/job_application.snapshot.json',
  'snapshots/s28-v1/manifest.json',
  'snapshots/s28-v1/student_default.snapshot.json',
])

async function copyFixtureFile(sourceRoot, destinationRoot, relativePath) {
  const destination = join(destinationRoot, relativePath)
  await mkdir(dirname(destination), { recursive: true })
  await copyFile(
    join(sourceRoot, relativePath),
    destination,
    constants.COPYFILE_FICLONE,
  )
}

export async function materializeSliteFoundationFixture({ sourceRoot, destinationRoot }) {
  const pythonModules = (await readdir(sourceRoot, { withFileTypes: true }))
    .filter((entry) => entry.isFile() && entry.name.endsWith('.py'))
    .map((entry) => entry.name)
    .sort()
  const relativePaths = [...pythonModules, ...FOUNDATION_DATA_FILES]

  await Promise.all(relativePaths.map((relativePath) => (
    copyFixtureFile(sourceRoot, destinationRoot, relativePath)
  )))

  return { fileCount: relativePaths.length }
}

export function buildSliteFoundation({ python, sourceRoot, destinationRoot }) {
  const result = spawnSync(
    python,
    ['-B', join(sourceRoot, 'tools/build_synthetic_foundation.py'), '--output-dir', destinationRoot],
    { encoding: 'utf8', timeout: 30_000 },
  )
  if (result.status !== 0) {
    throw new Error('Could not create the synthetic S-Lite foundation', { cause: result.error })
  }
}
