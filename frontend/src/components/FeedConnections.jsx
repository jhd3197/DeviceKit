import {useEffect, useState} from 'react'
import {Link} from 'react-router-dom'
import {api} from '../api'
import SourceIntake, {intakeKinds} from './SourceIntake'

const field = 'rounded border border-main bg-card px-2 py-1.5'
const button = 'rounded border border-main px-2 py-1.5 hover:bg-hover disabled:opacity-50'
const empty = {name:'', url:'', kind:'rss', secret_id:'', min_interval_minutes:'15', max_age_hours:''}

export default function FeedConnections({onChange, onReviewPackage, installations=[]}) {
  const [data, setData] = useState(null)
  const [form, setForm] = useState(empty)
  const [selected, setSelected] = useState('')
  const [items, setItems] = useState(null)
  const [digests, setDigests] = useState([])
  const [cursors, setCursors] = useState([])
  const cursor = cursors.at(-1)
  const [created, setCreated] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(()=>{
    let current = true
    api.feedConnections().then(r=>{if(current) setData(r)}).catch(e=>{if(current) setError(e.message)})
    return ()=>{current=false}
  },[refresh])
  useEffect(()=>{
    let current = true
    setItems(null)
    setDigests([])
    if (selected) Promise.all([api.feedItems(selected, cursor), api.feedDigests(selected)]).then(([page, history])=>{
      if(current) {setItems(page);setDigests(history)}
    })
      .catch(e=>{if(current) setError(e.message)})
    return ()=>{current=false}
  },[selected, cursor, refresh])
  const source = data?.sources.find(s=>s.id===selected)
  const input = key => ({value:form[key],onChange:e=>setForm({...form,[key]:e.target.value}),className:field})
  const run = async fn => {
    setBusy(true);setError('')
    try { await fn() } catch(e) {setError(e.message)} finally {setBusy(false)}
  }
  const choose = id=>{setSelected(id);setCursors([]);setCreated(null)}
  return <div className="grid gap-3">
    {error && <p role="alert">{error}</p>}
    {data && <>
      <label className="grid gap-1">Workspace feed
        <select className={field} value={selected} onChange={e=>choose(e.target.value)}>
          <option value="">Choose a connection</option>
          {data.sources.map(s=><option key={s.id} value={s.id}>{s.name}{s.enabled?'':' (disabled)'}</option>)}
        </select>
      </label>
      {source && <>
        <p>{intakeKinds[source.kind] || [source.host,source.kind==='rss'?'RSS / Atom':'JSON Feed',source.uses_vault?'Vault credential':'Public feed'].join(' · ')}
          {' · at most once every '+source.min_interval_minutes+' min'}
          {source.max_age_hours && ' · items up to '+source.max_age_hours+' h old'}</p>
        {intakeKinds[source.kind] && <SourceIntake key={source.id+'/'+source.revision} source={source} canManage={data.can_manage} installations={installations}
          onDelivery={()=>setRefresh(n=>n+1)}/>}
        <div className="flex flex-wrap gap-2">
          {source.enabled && source.kind === 'reader-reminders' && <button className={button}
            onClick={()=>onReviewPackage('devicekit/reader-reminders/1')}>Review reminder template</button>}
          {source.enabled && source.kind !== 'reader-reminders' && <button className={button} disabled={busy || !!created} onClick={()=>run(async()=>{
            const flow = await api.createAutomation({name:'Collect '+source.name,steps:[{id:'collect',type:'collect_feed_items',
              config:{source_id:source.id,source_revision:source.revision}}]})
            setCreated(flow.id);await onChange()
          })}>Create collection workflow</button>}
          {data.can_manage && <button className={button} disabled={busy} onClick={()=>run(async()=>{
            await api.setFeedEnabled(source.id,!source.enabled,source.revision)
            setCreated(null);setRefresh(n=>n+1);await onChange()
          })}>{source.enabled?'Disable this connection':'Enable this connection'}</button>}
          <button className={button} onClick={()=>{setCursors([]);setRefresh(n=>n+1)}}>Refresh inbox</button>
        </div>
        {created && <Link className="underline" to={'/automations/'+created+'/edit'}>Open collection workflow</Link>}
        {digests.length > 0 && <details><summary>Recent digests</summary>
          <ul>{digests.map(d=><li key={d.id}><Link className="underline" to={'/automations/feeds/'+source.id+'/digests/'+d.id}>
            {new Date(d.created_at*1000).toLocaleString()} · {d.count} {d.count===1?'item':'items'}
          </Link></li>)}</ul>
        </details>}
        {items && <div>
          <strong>{items.count} collected {items.count===1?'item':'items'}</strong>
          <ul className="divide-y divide-main">{items.items.map(i=><li className="py-2 break-words" key={i.id}>
            {i.url ? <a href={i.url} className="underline" target="_blank" rel="noreferrer">{i.title}</a> : i.title}
            {i.published_at != null && <p>{new Date(i.published_at*1000).toLocaleString()}</p>}
          </li>)}</ul>
          <div className="flex gap-2">
            {cursors.length>0 && <button className={button} onClick={()=>setCursors(c=>c.slice(0,-1))}>Previous items</button>}
            {items.next_cursor && <button className={button} onClick={()=>setCursors(c=>[...c,items.next_cursor])}>More items</button>}
          </div>
        </div>}
      </>}
      {data.can_manage && <details open={!data.sources.length}><summary>Add a feed connection</summary>
        <form className="mt-2 grid gap-2" onSubmit={e=>{e.preventDefault();run(async()=>{
          const saved = await api.createFeed({...form,url:intakeKinds[form.kind]?'':form.url,
            secret_id:intakeKinds[form.kind]?null:form.secret_id || null,
            min_interval_minutes:Number(form.min_interval_minutes),max_age_hours:form.max_age_hours?Number(form.max_age_hours):null})
          setForm(empty);choose(saved.id);setRefresh(n=>n+1);await onChange()
        })}}>
          <label className="grid gap-1">Connection name<input {...input('name')} required maxLength={80}/></label>
          <label className="grid gap-1">Connection type<select {...input('kind')}><option value="rss">RSS / Atom</option><option value="json">JSON Feed</option>
            {Object.entries(intakeKinds).map(([key,name])=><option value={key} key={key}>{name}</option>)}</select></label>
          {form.kind==='share-review' && <p>Collected X posts appear in your review inbox under the connection name. Other shared links stay in this source.</p>}
          {!intakeKinds[form.kind] && <><label className="grid gap-1">HTTPS feed URL<input {...input('url')} required type="url" placeholder="https://example.org/feed.xml"/></label>
          <label className="grid gap-1">Bearer credential<select {...input('secret_id')}>
            <option value="">Public feed</option>{data.credentials.map(c=><option value={c.id} key={c.id}>{c.label}</option>)}
          </select></label>
          {form.secret_id && <p>The worker will send this vault credential to the HTTPS hostname above when a workflow polls the feed.</p>}</>}
          <label className="grid gap-1">Minimum poll interval (minutes)<input {...input('min_interval_minutes')} type="number" min={1} max={1440} required/></label>
          <label className="grid gap-1">Maximum item age (hours, optional)<input {...input('max_age_hours')} type="number" min={1} max={8760}/></label>
          <button className={button} disabled={busy}>Save feed connection</button>
        </form>
      </details>}
    </>}
    {!data && !error && <p>Loading connections…</p>}
  </div>
}
