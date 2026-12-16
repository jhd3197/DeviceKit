// EventSource cannot attach authorization headers. Use fetch for signed-in streams.
export function authenticatedEvents(url, headers) {
  const events = new EventTarget()
  const stop = new AbortController()
  let retryTimer

  async function listen() {
    try {
      const response = await fetch(url, {headers: {...headers(), Accept: 'text/event-stream'},
        signal: stop.signal, cache: 'no-store', redirect: 'error'})
      if (!response.ok || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
        await response.body?.cancel()
        if (response.status === 401 || response.status === 403) {
          events.onerror?.()
          return
        }
        throw new Error('Event stream unavailable')
      }
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
      let buffer = ''
      let type = 'message'
      let lines = []
      let size = 0
      try {
        while (!stop.signal.aborted) {
          const {value, done} = await reader.read()
          if (done) break
          buffer += value
          let end
          while (!stop.signal.aborted && (end = buffer.indexOf('\n')) >= 0) {
            if (end > 2_000_000) throw new Error('Event exceeds size limit')
            const line = buffer.slice(0, end).replace(/\r$/, '')
            buffer = buffer.slice(end + 1)
            if (line === '') {
              if (lines.length) events.dispatchEvent(new MessageEvent(type, {data: lines.join('\n')}))
              type = 'message'
              lines = []
              size = 0
            } else if (line.startsWith('event:')) {
              type = line.slice(6).trim() || 'message'
            } else if (line.startsWith('data:')) {
              const data = line.slice(5).replace(/^ /, '')
              lines.push(data)
              size += data.length + 1
            }
            if (size > 2_000_000) throw new Error('Event exceeds size limit')
          }
          if (buffer.length > 2_000_000) throw new Error('Event exceeds size limit')
        }
      } finally {
        await reader.cancel()
      }
    } catch {
      if (!stop.signal.aborted) events.onerror?.()
    }
    if (!stop.signal.aborted) retryTimer = setTimeout(listen, 2000)
  }

  events.close = () => {
    stop.abort()
    clearTimeout(retryTimer)
  }
  listen()
  return events
}
