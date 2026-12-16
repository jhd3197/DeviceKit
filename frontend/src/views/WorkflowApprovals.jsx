import {useEffect, useState} from 'react'
import {Link, useParams} from 'react-router-dom'
import {api} from '../api'

const button = 'rounded border border-main px-3 py-1.5 text-sm disabled:opacity-50'
const date = seconds => new Date(seconds*1000).toLocaleString()

export default function WorkflowApprovals() {
  const {approvalId} = useParams()
  const [state, setState] = useState('pending')
  const [offset, setOffset] = useState(0)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [revision, setRevision] = useState(0)
  useEffect(()=>{
    let active = true
    setData(null)
    setError('')
    const query = approvalId ? api.workflowApproval(approvalId) : api.workflowApprovals(state, offset)
    query.then(result=>{
      if (!active) return
      if (!approvalId && offset && !result.items.length) setOffset(0)
      else setData(result)
    }).catch(err=>{if(active) setError(err.message)})
    return ()=>{active=false}
  },[approvalId, state, offset, revision])
  useEffect(()=>{
    if (!approvalId || data?.state !== 'pending') return
    const delay = Math.max(100, data.expires_at*1000-Date.now()+100)
    const timer = setTimeout(()=>setRevision(n=>n+1),delay)
    return ()=>clearTimeout(timer)
  },[approvalId,data])

  async function decide(decision) {
    setBusy(true)
    setError('')
    try {
      const result = await api.decideWorkflowApproval(approvalId, {decision, fingerprint:data.fingerprint})
      setData({...data,...result})
    } catch(err) {
      setError(err.message)
      if (err.status === 409) {
        try {setData(await api.workflowApproval(approvalId))} catch { /* Keep the decision error. */ }
      }
    } finally {setBusy(false)}
  }
  const summary = data?.summary
  return <main className="space-y-4 overflow-y-auto p-6">
    <Link className="text-sm underline" to={approvalId?'/automations/approvals':'/automations/reviews'}>
      {approvalId?'All run approvals':'Run reviews'}
    </Link>
    <h1 className="text-xl font-semibold">{summary?.name || 'Run approvals'}</h1>
    {error && <p role="alert">{error}</p>}
    {!approvalId && <div className="flex gap-2">
      <label>Show <select className={button} value={state} onChange={e=>{setState(e.target.value);setOffset(0)}}>
        <option value="pending">Awaiting approval</option><option value="history">Decision history</option>
      </select></label>
      <button className={button} onClick={()=>setRevision(n=>n+1)}>Refresh</button>
    </div>}
    {!data && !error && <p>Loading approvals…</p>}
    {!approvalId && data?.items && <>
      {!data.count ? <p>{state==='pending'?'No requests await approval.':'No past decisions.'}</p> :
        <ul className="divide-y divide-main">{data.items.map(row=><li key={row.id} className="py-3">
          <Link className="underline" to={'/automations/approvals/'+row.id}>{row.summary.name}</Link>
          <p>{row.state} · {row.summary.binding || row.summary.device || 'This PC'} · {date(row.created_at)}</p>
        </li>)}</ul>}
      <div className="flex gap-2">
        {offset>0 && <button className={button} onClick={()=>setOffset(n=>n-25)}>Previous requests</button>}
        {offset+25<data.count && <button className={button} onClick={()=>setOffset(n=>n+25)}>More requests</button>}
      </div>
    </>}
    {approvalId && summary && <>
      <p>Requested by {data.requested_by} · {date(data.created_at)}</p>
      {data.parent_run && <Link className="underline" to={'/automations/runs/'+data.parent_run}>Open requesting run</Link>}
      <p>Target · {summary.binding || summary.device || 'This PC'}{summary.binding && ' · '+summary.device}</p>
      {data.phone && <p>Android user {data.phone.android_user} · profile serial {data.phone.user_serial}
        {Object.entries(data.phone.packages).map(([pkg,v])=><span key={pkg}> · {pkg} version code {v}</span>)}
      </p>}
      {summary.app_accounts?.length > 0 && <p>Reader accounts · {summary.app_accounts.join(', ')}</p>}
      {summary.execution_limits && <p>Run limits · {summary.execution_limits.seconds} seconds · {summary.execution_limits.attempts} step attempts</p>}
      {summary.item && <Link className="underline" to={'/automations/feeds/'+summary.item.source_id+'/digests/'+summary.item.digest_id}>
        Review {summary.item.source_name} digest · {summary.item.items} items
      </Link>}
      {summary.completed_before_approval != null && <p>{summary.completed_before_approval} {summary.completed_before_approval === 1 ? 'step' : 'steps'} completed before this decision.</p>}
      {summary.decisions?.map(d=><details key={d.node}><summary className="cursor-pointer">Review {d.type} decision · {d.node}</summary>
        <pre className="mt-1 whitespace-pre-wrap break-all text-xs">{d.condition.condition || JSON.stringify(d.condition,null,2)}</pre>
        <ul>{d.paths.map((p,i)=><li key={i}>{p.port} → {p.next}</li>)}</ul>
      </details>)}
      <h2 className="font-semibold">{summary.next_approval_step ? 'Actions before the next decision' : summary.completed_before_approval != null ? 'Remaining actions' : 'Actions this workflow can run'}</h2>
      {summary.next_approval_step && <p>The workflow pauses again at step {summary.next_approval_step}.</p>}
      <ol className="list-decimal space-y-1 pl-5">{summary.actions.map((a,i)=><li key={i}>
        {a.workflow!==summary.name && a.workflow+' · '}{a.description}{a.item && ' · '+a.item}
        {a.check && ' · '+a.check}{a.revision && ' · revision '+a.revision}
        {a.selectors && <p className="break-all text-sm">{a.selectors.join(' / ')}</p>}
      </li>)}</ol>
      {data.state==='pending' ? <>
        <p>Awaiting approval until {date(data.expires_at)}. The phone is available for other runs.</p>
        {data.can_decide && <div className="flex gap-2">
          <button className={button} disabled={busy} onClick={()=>decide('approve')}>{summary.completed_before_approval != null ? 'Approve and continue run' : 'Approve and queue run'}</button>
          <button className={button} disabled={busy} onClick={()=>decide('decline')}>Decline request</button>
        </div>}
      </> : <p>Decision · {data.state}{data.decided_by && ' · '+data.decided_by}
        {data.decided_at && ' · '+date(data.decided_at)}</p>}
      {data.run_id && data.run_id !== data.parent_run && <Link className="underline" to={'/automations/runs/'+data.run_id}>Open approved run</Link>}
    </>}
  </main>
}
