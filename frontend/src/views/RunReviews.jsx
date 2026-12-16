import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'

const decisions = {
  observed_complete: 'Effect confirmed',
  observed_no_effect: 'No effect observed',
  closed_unconfirmed: 'Outcome still unknown',
}
const control = 'border border-main rounded bg-body text-strong px-3 py-1.5 text-sm'
const pageSize = 25

export function RunObservation({ run, onResolved }) {
  const [decision, setDecision] = useState('')
  const [note, setNote] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  async function submit(event) {
    event.preventDefault()
    setSaving(true)
    setError('')
    try {
      onResolved(await api.resolveRunReview(run.id, { decision, note }))
    } catch (err) {
      if (err.status === 409) {
        try {
          const current = await api.getAutomationRun(run.id)
          if (current.review_receipt) {
            onResolved(current.review_receipt)
            return
          }
        } catch { /* Keep the original conflict visible. */ }
      }
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  const receipt = run.review_receipt
  return (
    <section className="bg-card border border-main rounded p-4 space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-strong">{receipt ? 'Recorded observation' : 'Review this run'}</h3>
        <Link to="/automations/reviews" className="text-sm underline">Run reviews</Link>
      </div>
      {receipt ? <div className="text-sm space-y-1">
        <p>{decisions[receipt.decision]} · {new Date(receipt.resolved_at * 1000).toLocaleString()}</p>
        <p className="whitespace-pre-wrap break-words">{receipt.note}</p>
        <p className="text-xs text-zinc-400">Recorded by {receipt.actor}</p>
      </div> : <form onSubmit={submit} className="grid gap-3 max-w-xl">
        <p className="text-sm">Check the item on the assigned phone or in the destination, then record what you found.</p>
        <label className="grid gap-1 text-xs">Observed outcome
          <select className={control} required value={decision} onChange={e => setDecision(e.target.value)}>
            <option value="">Choose an outcome</option>
            {Object.entries(decisions).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs">Evidence
          <textarea className={control} rows={2} required maxLength={1000} value={note}
            onChange={e => setNote(e.target.value)} placeholder="What did you check?" />
        </label>
        {error && <p role="alert" className="text-sm text-err">{error}</p>}
        <button type="submit" disabled={saving || !decision || !note.trim()}
          className={control + ' justify-self-start disabled:opacity-50'}>{saving ? 'Recording…' : 'Record observation'}</button>
      </form>}
    </section>
  )
}

export default function RunReviews() {
  const [state, setState] = useState('open')
  const [offset, setOffset] = useState(0)
  const [refresh, setRefresh] = useState(0)
  const [page, setPage] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setPage(null)
    setError('')
    api.getRunReviews(state, offset, pageSize).then(data => {
      if (!active) return
      if (offset && !data.reviews.length) setOffset(0)
      else setPage(data)
    }).catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [state, offset, refresh])

  return (
    <main className="p-6 overflow-y-auto space-y-4">
      <Link className="text-sm underline" to="/automations">Automations</Link>
      <h2 className="text-xl text-strong font-semibold">Run reviews</h2>
      <Link className="text-sm underline" to="/automations/approvals">Pending run approvals</Link>
      <div className="flex flex-wrap gap-2">
        <label className="text-sm">Show <select className={control} value={state}
          onChange={e => { setOffset(0); setState(e.target.value) }}>
          <option value="open">Awaiting review</option>
          <option value="resolved">Reviewed</option>
        </select></label>
        <button className={control} onClick={() => setRefresh(n => n + 1)}>Refresh</button>
      </div>
      {error ? <p role="alert" className="text-err">{error}</p> : !page ? <p>Loading reviews…</p> :
        !page.count ? <p>{state === 'open' ? 'No runs await review.' : 'No observations recorded yet.'}</p> : <>
          <ul className="divide-y divide-border-main">
            {page.reviews.map(item => <li key={item.id} className="py-3">
              <Link className="block text-strong underline" to={'/automations/runs/' + item.id}>{item.automation_name || 'Unnamed workflow'}</Link>
              <p className="text-xs text-zinc-400">{item.device_id} · {new Date(item.finished_at * 1000).toLocaleString()}
                {item.review_receipt && ' · ' + decisions[item.review_receipt.decision]}</p>
            </li>)}
          </ul>
          <div className="flex items-center gap-2 text-sm">
            <button disabled={!offset} className={control + ' disabled:opacity-50'} onClick={() => setOffset(offset - pageSize)}>Previous</button>
            <span>{offset + 1}–{offset + page.reviews.length} of {page.count}</span>
            <button disabled={offset + pageSize >= page.count} className={control + ' disabled:opacity-50'} onClick={() => setOffset(offset + pageSize)}>Next</button>
          </div>
        </>}
    </main>
  )
}
