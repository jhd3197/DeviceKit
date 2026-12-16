import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'

const field = 'border border-main rounded bg-body px-3 py-1.5 text-sm'
const button = field + ' hover:bg-hover disabled:opacity-50'

export default function SharedPosts() {
  const [url, setUrl] = useState('')
  const [topic, setTopic] = useState('')
  const [view, setView] = useState('inbox')
  const [offset, setOffset] = useState(0)
  const [page, setPage] = useState(null)
  const [revision, setRevision] = useState(0)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    setPage(null)
    setError('')
    const load = view === 'digest' ? api.getSharedPostDigest() : api.getSharedPosts(view, offset)
    load.then(data => {
      if (!active) return
      if (view !== 'digest' && offset && !data.items.length) setOffset(0)
      else setPage(data)
    }).catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [view, offset, revision])

  async function mutate(operation) {
    setBusy(true)
    setError('')
    setMessage('')
    try {
      await operation()
      setRevision(n => n + 1)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  function share(event) {
    event.preventDefault()
    mutate(async () => {
      const result = await api.sharePost(url.trim(), topic.trim())
      setMessage(result.created ? 'Post added.' : result.item.dismissed ? 'This post was already dismissed.' : 'This post is already in the inbox.')
      setUrl('')
      setOffset(0)
    })
  }

  return <main className="p-6 overflow-y-auto space-y-5">
    <Link to="/automations" className="underline text-sm">Automations</Link>
    <h2 className="text-xl text-strong font-semibold">Shared posts</h2>
    <form onSubmit={share} className="flex flex-wrap items-end gap-2">
      <label className="grid gap-1 text-xs flex-1 min-w-48 max-w-xl">X post link
        <input type="url" required maxLength={2048} value={url} className={field} placeholder="https://x.com/…/status/…"
          onChange={e => setUrl(e.target.value)} /></label>
      <label className="grid gap-1 text-xs">Topic (optional)
        <input value={topic} maxLength={80} className={field} onChange={e => setTopic(e.target.value)} /></label>
      <button type="submit" disabled={busy || !url.trim()} className={button}>Add post</button>
    </form>
    {message && <p role="status" className="text-sm">{message}</p>}
    {error && <p role="alert" className="text-sm text-err">{error}</p>}
    <div className="flex gap-2">
      {Object.entries({ inbox: 'Inbox', dismissed: 'Dismissed', digest: 'Digest' }).map(([key, label]) =>
        <button key={key} className={button + (view === key ? ' bg-card font-semibold text-strong' : '')}
          aria-pressed={view === key} onClick={() => { setView(key); setOffset(0) }}>{label}</button>)}
      <button className={button} onClick={() => setRevision(n => n + 1)}>Refresh</button>
    </div>
    {!page ? !error && <p>Loading…</p> : view === 'digest' && page.groups ? <>
      <p className="text-sm">Latest {page.included} of {page.total} inbox posts</p>
      {page.groups.map(group => <section key={group.topic} className="space-y-1">
        <h3 className="text-strong font-semibold">{group.topic || 'Uncategorized'}</h3>
        <ul>{group.links.map(link => <li key={link}><a className="text-sm underline" href={link}
          target="_blank" rel="noopener noreferrer">{link}</a></li>)}</ul>
      </section>)}
    </> : page.items && <>
      {!page.count && <p>{view === 'inbox' ? 'No posts in the inbox.' : 'No dismissed posts.'}</p>}
      <ul className="divide-y divide-border-main">{page.items.map(item => <li key={item.post_id} className="py-3 flex items-center gap-3 justify-between">
        <div><a className="text-strong underline" href={item.url} target="_blank" rel="noopener noreferrer">Open post {item.post_id}</a>
          <p className="text-xs text-zinc-400">{item.topic || 'Uncategorized'} · {new Date(item.created_at * 1000).toLocaleDateString()}</p>
        </div>
        {!item.dismissed && <button disabled={busy} className={button} onClick={() => mutate(async () => {
          await api.dismissPost(item.post_id)
          setMessage('Post dismissed.')
        })}>Dismiss</button>}
      </li>)}</ul>
      {page.count > 25 && <div className="flex gap-2 items-center text-sm">
        <button className={button} disabled={!offset} onClick={() => setOffset(offset - 25)}>Previous</button>
        <span>{offset + 1}–{offset + page.items.length} of {page.count}</span>
        <button className={button} disabled={offset + 25 >= page.count} onClick={() => setOffset(offset + 25)}>Next</button>
      </div>}
    </>}
  </main>
}
