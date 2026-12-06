const datePattern = /^\d{4}-\d{2}-\d{2}$/
const utf8Encoder = new TextEncoder()

function isValidDate(value) {
  if (!datePattern.test(value)) {
    return false
  }

  const date = new Date(`${value}T00:00:00Z`)
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value
}

function toIcsDate(value) {
  return value.replaceAll('-', '')
}

function getNextDate(value) {
  const date = new Date(`${value}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() + 1)
  return date.toISOString().slice(0, 10)
}

function escapeIcsText(value = '') {
  return String(value)
    .replace(/\r\n|\r|\n/gu, '\n')
    .replace(/[\u0000-\u0009\u000b-\u001f\u007f]/gu, '')
    .replaceAll('\\', '\\\\')
    .replaceAll('\n', '\\n')
    .replaceAll(',', '\\,')
    .replaceAll(';', '\\;')
}

function foldIcsLine(line) {
  const segments = []
  let currentSegment = ''
  let currentOctets = 0
  let segmentLimit = 75

  for (const character of line) {
    const characterOctets = utf8Encoder.encode(character).length

    if (currentSegment && currentOctets + characterOctets > segmentLimit) {
      segments.push(currentSegment)
      currentSegment = character
      currentOctets = characterOctets
      segmentLimit = 74
      continue
    }

    currentSegment += character
    currentOctets += characterOctets
  }

  segments.push(currentSegment)
  return segments.join('\r\n ')
}

function createEventUid(event) {
  return `${event.id || event.title}-${event.startDate}@noticepilot.example`
}

export function getExportableCalendarEvents(analysisResult) {
  if (!analysisResult) {
    return []
  }

  return analysisResult.calendarEvents.filter(
    (event) => event.selected && isValidDate(event.startDate),
  )
}

export function generateIcs(analysisResult) {
  const events = getExportableCalendarEvents(analysisResult)

  return [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//NoticePilot//Calendar Export//EN',
    'CALSCALE:GREGORIAN',
    ...events.flatMap((event) => [
      'BEGIN:VEVENT',
      `UID:${escapeIcsText(createEventUid(event))}`,
      `SUMMARY:${escapeIcsText(event.title)}`,
      `DTSTART;VALUE=DATE:${toIcsDate(event.startDate)}`,
      `DTEND;VALUE=DATE:${toIcsDate(getNextDate(event.startDate))}`,
      event.description ? `DESCRIPTION:${escapeIcsText(event.description)}` : '',
      'END:VEVENT',
    ]),
    'END:VCALENDAR',
    '',
  ]
    .filter(Boolean)
    .map(foldIcsLine)
    .join('\r\n')
}
