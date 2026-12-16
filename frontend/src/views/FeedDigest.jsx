import {useEffect, useState} from 'react'
import {Link, useParams} from 'react-router-dom'
import {api} from '../api'

export default function FeedDigest() {
  const {sourceId, digestId} = useParams()
  const [digest, setDigest] = useState(null)
  const [error, setError] = useState('')
  useEffect(()=>{
    let active = true
    setDigest(null)
    setError('')
    api.feedDigest(sourceId, digestId).then(result=>{if (active) setDigest(result)})
      .catch(err=>{if (active) setError(err.message)})
    return ()=>{active=false}
  },[sourceId,digestId])
  return <main className="max-w-3xl mx-auto space-y-4 p-5">
    <Link to="/automations" className="text-sm underline">Automations</Link>
    <h1 className="text-xl font-semibold">{digest ? digest.source+' digest' : 'Feed digest'}</h1>
    {error && <p role="alert">{error}</p>}
    {!digest && !error && <p>Loading digest…</p>}
    {digest && <>
      <p>{new Date(digest.created_at*1000).toLocaleString()} · {digest.items.length} {digest.items.length===1?'item':'items'}</p>
      <ol className="divide-y divide-main">{digest.items.map(item=><li key={item.id} className="py-3 break-words">
        {item.url ? <a className="font-semibold underline" href={item.url} target="_blank" rel="noreferrer">{item.title}</a> : <strong>{item.title}</strong>}
        {item.published_at!=null && <p className="text-sm">{new Date(item.published_at*1000).toLocaleString()}</p>}
      </li>)}</ol>
    </>}
  </main>
}
