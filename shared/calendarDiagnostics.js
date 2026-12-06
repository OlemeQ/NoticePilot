// Local diagnostic data only. Never accept request objects or raw error text.
import { closeSync, constants, fstatSync, ftruncateSync, lstatSync, mkdirSync, openSync, writeSync } from 'node:fs'
import { dirname, isAbsolute, join, parse } from 'node:path'

const enums = {
  event: new Set(['network_unavailable', 'network_recovered', 'identity_changed',
    'child_start_requested', 'child_stop_requested', 'child_exited', 'supervisor_error',
    'request_finished', 'request_aborted']),
  reason: new Set(['discovery_failed', 'identity_changed', 'shutdown', 'unexpected_exit',
    'launch_failed', 'success', 'not_found', 'timeout', 'unavailable', 'invalid_result', 'client_closed']),
  stage: new Set(['wifi_device', 'ipv4', 'subnet', 'ipv6', 'hostname', 'unknown']),
  route: new Set(['published', 'academic']),
  method: new Set(['GET', 'HEAD', 'OTHER']),
}

// At most two 256-KiB files per single-writer channel; no timers or open handles.
// Size-based retention: the older slot is overwritten, never an arbitrary path.
export function createCalendarDiagnosticWriter({ directory, channel, maxBytes = 262144 } = {}) {
  if (!directory) return () => false
  if (!isAbsolute(directory) || !['server', 'lan'].includes(channel) ||
      !Number.isInteger(maxBytes) || maxBytes < 512 || maxBytes > 262144) {
    throw new TypeError('Invalid calendar diagnostic configuration')
  }
  let slot = null
  return (input) => {
    let fd
    try {
      if (!input || !enums.event.has(input.event)) return false
      const record = { at: new Date().toISOString(), channel }
      for (const [key, values] of Object.entries(enums)) {
        if (input[key] === undefined) continue
        if (!values.has(input[key])) return false
        record[key] = input[key]
      }
      for (const key of ['durationMs', 'retryMs', 'status']) {
        if (input[key] === undefined) continue
        if (!Number.isFinite(input[key]) || input[key] < 0 || input[key] > Number.MAX_SAFE_INTEGER) return false
        record[key] = Math.round(input[key])
      }
      const line = Buffer.from(JSON.stringify(record) + '\n')
      if (line.length > maxBytes) return false
      // Refuse symlink ancestors before creating the dedicated directory.
      for (let parent = dirname(directory); parent !== parse(parent).root; parent = dirname(parent)) {
        if (!lstatSync(parent).isDirectory()) return false
      }
      try { mkdirSync(directory, { mode: 0o700 }) } catch (error) {
        if (error.code !== 'EEXIST') throw error
      }
      const dir = lstatSync(directory)
      if (!dir.isDirectory() || (dir.mode & 0o077) || dir.uid !== process.getuid()) return false
      const paths = [0, 1].map((n) => join(directory, `${channel}.${n}.jsonl`))
      const stats = paths.map((path) => {
        try { return lstatSync(path) } catch (error) { if (error.code === 'ENOENT') return null; throw error }
      })
      if (stats.some((s) => s && (!s.isFile() || s.nlink !== 1 || (s.mode & 0o077) || s.uid !== process.getuid()))) return false
      if (slot === null) slot = stats[1] && (!stats[0] || stats[1].mtimeMs > stats[0].mtimeMs) ? 1 : 0
      const rotate = (stats[slot]?.size ?? 0) + line.length > maxBytes
      if (rotate) slot = 1 - slot
      fd = openSync(paths[slot], constants.O_CREAT | constants.O_WRONLY | constants.O_APPEND | constants.O_NOFOLLOW, 0o600)
      const stat = fstatSync(fd)
      if (!stat.isFile() || stat.nlink !== 1 || (stat.mode & 0o077) || stat.uid !== process.getuid()) return false
      if (rotate) ftruncateSync(fd, 0)
      writeSync(fd, line)
      return true
    } catch {
      // Diagnostics must not turn a successful feed or recovery into a failure.
      return false
    } finally {
      if (fd !== undefined) closeSync(fd)
    }
  }
}

export function emitCalendarDiagnostic(diagnose, record) {
  try { diagnose?.(record) } catch { /* Preserve the application outcome. */ }
}
