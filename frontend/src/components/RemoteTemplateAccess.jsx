import React, { useEffect, useState } from 'react'
import { api } from '../api'

const button = 'rounded border border-border-alt px-3 py-2 font-semibold hover:bg-hover disabled:opacity-50'
const timestamp = value => new Date(value * 1000).toLocaleString()

export default function RemoteTemplateAccess() {
  const [data, setData] = useState(null)
  const [edit, setEdit] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let current = true
    api.templateAccess().then(result => { if (current) setData(result) })
      .catch(e => { if (current) setError(e.message) })
    return () => { current = false }
  }, [])
  async function request(change) {
    setBusy(true)
    setError('')
    try {
      setData(await api.templateAccess(change))
      setEdit(null)
    } catch (e) {setError(e.message)}
    finally {setBusy(false)}
  }
  return <div className="space-y-3">
    {error && <p role="alert" className="text-amber-500">{error}</p>}
    <button className={button} onClick={()=>request()} disabled={busy}>Refresh access</button>
    {!data ? <p>Loading grants…</p> : !data.configured ?
      <p>Remote access has no local host policy. To pair a PC, initialize the template host and transfer its public client kit.</p> :
      <>
        <p>Configured host · {data.host}:{data.port || 7320}</p>
        <p>Approved templates · {data.templates.join(', ') || 'None'}</p>
        <h4 className="font-semibold">Client grants</h4>
        {!data.clients.length && <p>No PCs have a grant.</p>}
        {data.clients.map(client => <div className="rounded border border-main p-3 space-y-2" key={client.name}>
          <p><strong>{client.name}</strong> · {client.ip} · {client.active ? 'Active' : 'Expired'}</p>
          <p>{client.templates.join(', ')} · {client.expires_at ? 'Expires '+timestamp(client.expires_at) : 'No expiry'}</p>
          {edit?.client !== client.name ? <div className="flex gap-2">
            {client.active && <button className={button} disabled={busy} onClick={()=>setEdit({client:client.name,action:'shorten',when:''})}>Shorten access</button>}
            <button className={button} disabled={busy} onClick={()=>setEdit({client:client.name,action:'revoke'})}>Revoke access</button>
          </div> : <div className="space-y-2">
            {edit.action==='shorten' ? <label className="grid gap-1">New expiration in local time
              <input type="datetime-local" className="rounded border border-border-alt bg-body p-2"
                value={edit.when} onChange={e=>setEdit({...edit,when:e.target.value})}/></label> :
              <p>Revoking this grant prevents {client.name} from starting new requests or retrieving its results.</p>}
            <div className="flex gap-2"><button className={button} disabled={busy || (edit.action==='shorten' && !edit.when)}
              onClick={()=>request({client:client.name,action:edit.action,fingerprint:data.fingerprint,
                ...(edit.when && {expires_at:new Date(edit.when).getTime()/1000})})}>
              {edit.action==='shorten'?'Apply expiration':'Confirm revocation'}</button>
              <button className={button} disabled={busy} onClick={()=>setEdit(null)}>Keep current grant</button></div>
          </div>}
        </div>)}
        <details><summary className="cursor-pointer font-semibold">Access history ({data.history.length})</summary>
          <ul className="mt-2 divide-y divide-main">{data.history.map((event, i) =>
            <li className="py-1" key={i}>{timestamp(event.time)} · {event.action} · {event.subject} · {event.actor}</li>)}</ul>
        </details>
      </>}
  </div>
}
