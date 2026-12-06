import { emitCalendarDiagnostic } from '../../../shared/calendarDiagnostics.js'

export function calendarRequestDiagnostics(route, diagnose) {
  return (request, response, next) => {
    if (!diagnose) { next(); return }
    const started = performance.now()
    let recorded = false
    const finish = (aborted) => {
      if (recorded) return
      recorded = true
      const status = aborted ? 0 : response.statusCode
      emitCalendarDiagnostic(diagnose, {
        event: aborted ? 'request_aborted' : 'request_finished', route,
        method: ['GET', 'HEAD'].includes(request.method) ? request.method : 'OTHER',
        status, durationMs: Math.max(0, performance.now() - started),
        reason: aborted ? 'client_closed' : response.locals.calendarDiagnosticReason ??
          (status === 200 ? 'success' : status === 404 ? 'not_found' : 'unavailable'),
      })
    }
    response.once('finish', () => finish(false))
    response.once('close', () => finish(!response.writableFinished))
    next()
  }
}
