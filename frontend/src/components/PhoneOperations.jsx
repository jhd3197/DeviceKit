import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'

const button = 'rounded border border-border-alt px-3 py-2 font-semibold hover:bg-hover disabled:opacity-50'
const clock = value => new Date(value * 1000).toLocaleTimeString()

function Activity({ rows, waiting }) {
  return <div>
    <h4 className="mb-1 font-semibold">{waiting ? 'Waiting for a screen' : 'Screen owners'}</h4>
    {rows.length === 0 ? <p>{waiting ? 'No runs waiting' : 'No screens reserved'}</p> :
      <ul className="divide-y divide-main">
        {rows.map(row => <li className="flex flex-wrap items-baseline justify-between gap-2 py-2" key={row.run_id || row.device}>
          <span>{row.run_id ? <Link className="underline" to={'/automations/runs/' + row.run_id}>{row.name}</Link> : row.name}
            {' · '}{row.device}</span>
          <span>{waiting ? 'Waiting since ' + clock(row.since) : 'Acquired ' + clock(row.acquired_at)}
            {waiting && row.deadline && ' · timeout ' + clock(row.deadline)}</span>
        </li>)}
      </ul>}
  </div>
}

export default function PhoneOperations() {
  const [report, setReport] = useState(null)
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let current = true
    api.phoneOperations().then(data => { if (current) setReport(data) })
      .catch(e => { if (current) setError(e.message) })
    return () => { current = false }
  }, [])
  async function update(data) {
    setBusy(true)
    setError('')
    try {
      setReport(await api.phoneOperations(data))
      if (data) setReason('')
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  return <div className="space-y-4">
    {error && <p role="alert" className="text-amber-500">{error}</p>}
    <button className={button} disabled={busy} onClick={() => update()}>Refresh activity</button>
    {report && <>
      <div className="space-y-2 border-y border-main py-3">
        <h4 className="font-semibold" role="status">{report.admission.paused ? 'New work is paused' : 'Accepting new work'}</h4>
        {report.can_manage && <>
          <p>Pausing blocks new workflows and phone screen reservations across all workspaces. Actions already holding a screen can finish. Resuming allows fresh runs.</p>
          {report.admission.paused
            ? <p>{report.admission.reason} · {report.admission.actor} · {clock(report.admission.changed_at)}</p>
            : <label className="grid gap-1">Reason for pausing
                <input className="rounded border border-border-alt bg-body px-2 py-1.5"
                  aria-label="Reason for pausing" maxLength={240} value={reason} onChange={e => setReason(e.target.value)}/>
              </label>}
          <button className={button} disabled={busy || (!report.admission.paused && !reason.trim())}
            onClick={() => update({ paused: !report.admission.paused, revision: report.admission.revision, reason })}>
            {report.admission.paused ? 'Resume new work' : 'Pause new work'}
          </button>
        </>}
      </div>
      <Activity rows={report.owners}/>
      <Activity rows={report.waiting} waiting/>
      <p className="text-[rgb(var(--text-secondary))]">Observed at {clock(report.observed_at)}</p>
    </>}
  </div>
}
