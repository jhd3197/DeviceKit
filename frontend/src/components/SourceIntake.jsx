import {useEffect, useState} from 'react'
import {api} from '../api'

export const intakeKinds = {file:'Selected feed file', share:'Shared link', 'share-review':'Shared links with X review',
  webhook:'Incoming webhook', 'reader-reminders':'Reader reminders'}
const field = 'block w-full rounded border border-main bg-card px-2 py-1.5'
const button = 'rounded border border-main px-2 py-1.5 hover:bg-hover disabled:opacity-50'

export default function SourceIntake({source, canManage, onDelivery, installations=[]}) {
  const [status, setStatus] = useState(null)
  const [file, setFile] = useState(null)
  const [format, setFormat] = useState('json')
  const [title, setTitle] = useState('')
  const [url, setUrl] = useState('')
  const [hours, setHours] = useState('24')
  const [grant, setGrant] = useState(null)
  const [message, setMessage] = useState('')
  const [installation, setInstallation] = useState('')
  const [review, setReview] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(()=>{
    let active = true
    api.sourceIntake(source.id).then(data=>{if(active) setStatus(data)}).catch(e=>{if(active) setError(e.message)})
    return ()=>{active=false}
  },[source.id, source.revision])
  async function perform(fn) {
    setBusy(true);setError('');setMessage('')
    try { await fn();setStatus(await api.sourceIntake(source.id)) }
    catch(e) { setError(e.message) }
    finally { setBusy(false) }
  }
  async function deliver(event) {
    event.preventDefault()
    await perform(async()=>{
      if (file && file.size > 512*1024) throw new Error('Choose a file of 512 KiB or less.')
      const result = source.kind==='file' ? await api.submitSource(source,format,file) :
        await api.submitSource(source,'item',JSON.stringify({id:url.trim(),title:title.trim(),url:url.trim()}))
      setMessage(result.staged+' staged · '+result.already_seen+' previously received · '+result.skipped.stale+' expired · '+result.skipped.invalid+' invalid'+
        (result.truncated?' · first 200 entries processed':''))
      setTitle('');setUrl('')
      onDelivery()
    })
  }
  function phoneImport(commit=false) {
    return perform(async()=>{
      const result = await api.phoneTask('import-android-shares',{source_id:source.id, revision:source.revision,
        link_id:installation, ...(commit && {commit:true,fingerprint:review.fingerprint})})
      if (!commit) {setReview(result);return}
      setReview(null)
      setMessage(result.staged+' staged · '+result.previously_imported+' previously imported · '+result.expired+' expired.'+
        (result.acknowledged?'':' Reconnect the phone and review again to acknowledge this batch.'))
      onDelivery()
    })
  }
  return <section className="grid gap-2 border-y border-main py-3">
    {status && source.kind!=='reader-reminders' && <p>{status.pending} pending collection</p>}
    {source.kind==='reader-reminders' && <p>Enable reminder collection in the intended Reader profile on your phone. Install the Collect Reader reminders template and bind it to this connection and profile.</p>}
    {source.enabled && ['file','share','share-review'].includes(source.kind) && <form onSubmit={deliver} className="grid gap-2">
      {source.kind==='file' ? <>
        <label>File format<select className={field} value={format} onChange={e=>setFormat(e.target.value)}>
          <option value="json">JSON Feed</option><option value="rss">RSS or Atom</option>
        </select></label>
        <label>Feed file<input className={field} type="file" required accept=".json,.xml,.atom,.rss"
          onChange={e=>setFile(e.target.files[0] || null)} /></label>
      </> : <>
        <label>Item title<input className={field} required maxLength={300} value={title} onChange={e=>setTitle(e.target.value)}/></label>
        <label>Shared URL<input className={field} required type="url" maxLength={2048} value={url} onChange={e=>setUrl(e.target.value)}/></label>
      </>}
      <button className={button} disabled={busy || (source.kind==='file' && !file)}>{source.kind==='file'?'Stage file items':'Stage shared link'}</button>
    </form>}
    {source.enabled && ['share','share-review'].includes(source.kind) && canManage && <>
      <label>Android shares<select className={field} value={installation} onChange={e=>{setInstallation(e.target.value);setReview(null)}}>
        <option value="">Choose a paired installation</option>
        {installations.map(phone=><option key={phone.id} value={phone.id}>{phone.device} · Android user {phone.android_user}</option>)}
      </select></label>
      {installations.length===0 && <p>Connect the phone and link it under Paired installations.</p>}
      <button className={button} disabled={!installation || busy} onClick={()=>phoneImport()}>Review links from phone</button>
      {review && <div className="grid gap-2">
        {review.items.length ? <><ul className="space-y-1">{review.items.map((item,i)=><li key={i}>
          <strong>{item.title}</strong><span className="block break-all">{item.url}</span>
        </li>)}</ul><p>{review.previously_imported} previously imported · {review.expired} expired</p>
          <button className={button} disabled={busy} onClick={()=>phoneImport(true)}>Import reviewed batch into {source.name}</button>
        </> : <p>No links waiting. On the phone, share a link to Save link to DeviceKit.</p>}
      </div>}
    </>}
    {source.kind==='webhook' && status && <>
      <p>{status.accepting_webhooks?'Delivery key expires '+new Date(status.key_expires_at*1000).toLocaleString():'No active delivery key'}</p>
      <code className="break-all">POST /hooks/sources/{source.id}</code>
      {canManage && source.enabled && <div className="grid gap-2">
        <label>Key lifetime (hours)<input type="number" className={field} min={1} max={720} value={hours} onChange={e=>setHours(e.target.value)}/></label>
        <button className={button} disabled={busy || !(Number.isInteger(Number(hours)) && +hours>=1 && +hours<=720)}
          onClick={()=>perform(async()=>setGrant(await api.sourceDeliveryKey(source.id,status.key_generation,Number(hours))))}>
          {status.accepting_webhooks?'Replace delivery key':'Issue delivery key'}
        </button>
        {grant?.token && <label>Copy this bearer key now<input className={field} readOnly value={grant.token} onFocus={e=>e.target.select()}/></label>}
        {status.accepting_webhooks && <button className={button} disabled={busy} onClick={()=>perform(async()=>{
          await api.sourceDeliveryKey(source.id,status.key_generation,0);setGrant(null)
        })}>Revoke delivery key</button>}
      </div>}
    </>}
    {message && <p role="status">{message}</p>}
    {error && <p role="alert">{error}</p>}
  </section>
}
