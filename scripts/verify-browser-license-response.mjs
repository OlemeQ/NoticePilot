import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'

const [origin, expectedFile = new URL('../dist/third-party-licenses.md', import.meta.url)] = process.argv.slice(2)

try {
  if (!origin) throw new Error('Usage: node scripts/verify-browser-license-response.mjs <origin> [notice-file]')
  const expected = await readFile(expectedFile)
  if (!expected.toString('utf8').startsWith('# Licenses\n')) {
    throw new Error('The built notice is missing its license heading')
  }
  const response = await fetch(new URL('/third-party-licenses.md', origin), {
    redirect: 'manual',
    signal: AbortSignal.timeout(5000),
  })
  if (response.status !== 200) throw new Error(`HTTP ${response.status} for the browser license notice`)
  const type = response.headers.get('content-type')?.split(';')[0]?.trim().toLowerCase()
  if (type !== 'text/markdown' && type !== 'text/plain') {
    throw new Error('Unexpected content type for the browser license notice')
  }
  const body = Buffer.from(await response.arrayBuffer())
  if (!body.equals(expected)) throw new Error('The HTTP response differs from the built notice')
  console.log(`Browser license notice SHA-256 ${createHash('sha256').update(body).digest('hex')}`)
} catch (error) {
  console.error(error.message)
  process.exitCode = 1
}
