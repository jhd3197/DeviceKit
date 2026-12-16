import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'

export default function ActionHealth({repair}) {
  const [mode, setMode] = useState('live')
  const [report, setReport] = useState(null)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('')
  const [revision, refresh] = useState(0)
  useEffect(() => {
    let current = true
    setReport(null)
    setError('')
    api.actionHealth(mode).then(result => { if (current) setReport(result) })
      .catch(e => { if (current) setError(e.message) })
    return () => { current = false }
  }, [mode, revision])

  const term = filter.trim().toLowerCase()
  const groups = (report?.groups || []).filter(row =>
    [row.name, row.device, row.package, row.version_code].join(' ').toLowerCase().includes(term))
  return <div className="grid gap-3">
    <div className="flex flex-wrap items-end gap-3">
      <label className="grid gap-1">Run mode
        <select className="rounded border border-main bg-card p-1.5" value={mode} onChange={e=>setMode(e.target.value)}>
          <option value="live">Live</option><option value="rehearsal">Rehearsal</option>
        </select>
      </label>
      <label className="grid gap-1">Filter results
        <input className="rounded border border-main bg-card p-1.5" placeholder="Phone, app version or action"
          value={filter} onChange={e=>setFilter(e.target.value)}/>
      </label>
      <button className="rounded border border-main px-2 py-1.5" onClick={()=>refresh(n=>n+1)}>Refresh results</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!error && !report && <p>Loading results…</p>}
    {report && <>
      <p>{report.observations} measured {report.observations === 1 ? 'attempt' : 'attempts'} in the last {report.days} days.
        {report.truncated && ' Showing the latest '+report.limit+'.'}</p>
      {!groups.length && <p>{term ? 'No matching action results.' : 'No action attempts recorded in this mode.'}</p>}
      <ul className="divide-y divide-main">{groups.map(row => {
        const {verified=0, failed=0, unconfirmed=0, started=0} = row.counts
        const finished = verified + failed + unconfirmed
        const percent = finished ? Math.round(100 * verified / finished) : null
        return <li key={row.id} className="space-y-1.5 py-3 break-words">
          <strong>{row.name} · v{row.revision}</strong>
          <p>{row.device} · {row.package} · {row.version_code == null ? 'App version unknown' : 'App version code '+row.version_code}</p>
          <p>{percent != null && percent+'% verified · '}{verified} verified · {failed} failed · {unconfirmed} unconfirmed
            {started > 0 && ' · '+started+' in progress'}</p>
          {Object.entries(row.reasons).map(([why,count])=><p key={why}>{why} ({count})</p>)}
          <div className="flex flex-wrap gap-3">
            <Link className="underline" to={'/automations/runs/'+row.last_run_id}>Latest run</Link>
            {row.last_failure_run_id && <>
              {row.last_run_id !== row.last_failure_run_id &&
                <Link className="underline" to={'/automations/runs/'+row.last_failure_run_id}>Latest failure</Link>}
               {(row.check_id || ['reader_ensure_saved','reader_check_saved'].includes(row.action)) &&
                 <button className="underline" onClick={()=>repair(row)}>Review action</button>}
            </>}
          </div>
        </li>
      })}</ul>
    </>}
  </div>
}
