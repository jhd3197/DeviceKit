// Cleaner: builtin extension frontend.
//
// SOURCE OF TRUTH. Synced verbatim into frontend/src/extensions/devicekit-cleaner/index.jsx
// by scripts/sync-builtin-frontends.mjs (CI enforces no drift). Do not edit the copy.
//
// A full page (CleanerPage) and a NodeDetail tab (CleanerTab) around one <Cleaner>. The page only
// shows what the backend decided: which apps may go, why, and which are refused. Hiding an app
// here protects nothing; the backend checks every list again before it touches the phone.
import React, { useCallback, useEffect, useRef, useState } from 'react'
import { api } from 'devicekit-sdk'

const SLUG = 'devicekit-cleaner'

export const contributions = {
  nav: [{ id: 'cleaner', label: 'Cleaner', route: '/x/cleaner', section: 'Extensions' }],
  routes: [{ path: '/x/cleaner', component: 'CleanerPage' }],
  widgets: [{ slot: 'node-detail.tabs', component: 'CleanerTab' }],
  page_titles: { '/x/cleaner': 'Cleaner' },
}

// ------------------------------------------------------------------ requests
// The SDK has no generic request yet, so this repeats the headers api.js sends.
const API = api.screenshotUrl('_').replace(/\/devices\/_\/screenshot$/, '')

async function call(path, method = 'GET', body) {
  const headers = { 'Content-Type': 'application/json' }
  const key = import.meta.env.VITE_API_KEY || localStorage.getItem('devicekit_api_key')
  const session = localStorage.getItem('devicekit_session')
  const workspace = localStorage.getItem('devicekit_workspace')
  if (key) headers['X-API-Key'] = key
  if (session) headers['X-Session-Token'] = session
  if (workspace) headers['X-Workspace-Id'] = workspace
  const res = await fetch(`${API}/ext/${SLUG}${path}`, {
    method,
    headers,
    body: body && JSON.stringify(body),
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new Error(data.error || res.statusText)
  return data
}

const onDevice = (id, path) => `/devices/${encodeURIComponent(id)}${path}`

// --------------------------------------------------------------------- words
function fmtSize(n) {
  if (n == null) return ''
  if (n < 1e6) return `${Math.max(1, Math.round(n / 1e3))} KB`
  if (n < 1e9) return `${Math.round(n / 1e6)} MB`
  return `${(n / 1e9).toFixed(1)} GB`
}

// "6 Nov 2026", as in the reasons the backend writes.
const fmtDay = (seconds) =>
  new Date(seconds * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })

const apps = (n) => `${n} ${n === 1 ? 'app' : 'apps'}`
const total = (list) => list.reduce((sum, a) => sum + (a.size_bytes || 0), 0)
const uninstalls = (list) => list.filter((a) => a.action === 'uninstall')
const switchOffs = (list) => list.filter((a) => a.action === 'switch_off')

/** "Uninstall 2 apps", "Switch off 1 app" or "Uninstall 2, switch off 1". */
function actionLabel(list) {
  const gone = uninstalls(list).length
  const off = switchOffs(list).length
  if (gone && off) return `Uninstall ${gone}, switch off ${off}`
  return gone ? `Uninstall ${apps(gone)}` : `Switch off ${apps(off)}`
}

const OUTCOME = {
  uninstall: { done: 'Uninstalled', failed: 'Could not uninstall' },
  switch_off: { done: 'Switched off', failed: 'Could not switch off' },
}
const outcome = (r) => OUTCOME[r.action][r.status] || 'Not confirmed'

const BUTTON =
  'px-3 py-1.5 text-xs rounded border border-main text-strong hover:bg-hover disabled:opacity-40'
const PRIMARY =
  'px-3 py-1.5 text-xs font-semibold rounded bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-40'
const LINK = 'text-xs text-[rgb(var(--text-secondary))] hover:text-strong underline underline-offset-2 disabled:opacity-40'

// --------------------------------------------------------------------- parts
function AppRow({ app, picked, onPick, onKeep, disabled }) {
  const id = `cleaner-${app.package}`
  return (
    <li className="flex items-start gap-3 px-4 py-3 border-b border-main last:border-b-0">
      <input
        id={id}
        type="checkbox"
        checked={picked}
        disabled={disabled || !app.selectable}
        onChange={() => onPick(app.package)}
        className="mt-1 w-4 h-4 shrink-0 accent-emerald-600"
      />
      <label htmlFor={id} className="flex-1 min-w-0">
        <span className="flex items-baseline gap-x-2 flex-wrap">
          <span className="text-sm font-medium text-strong">{app.name}</span>
          <span className="text-[11px] mono text-zinc-500 break-all">{app.package}</span>
        </span>
        <span className="block text-xs text-[rgb(var(--text-secondary))] mt-0.5 max-w-prose">{app.reasons.join(' ')}</span>
      </label>
      <div className="shrink-0 text-right w-24">
        <div className="text-xs mono text-strong">{fmtSize(app.size_bytes) || 'Size unknown'}</div>
        <div className="text-[11px] text-zinc-500 mt-0.5">
          {!app.selectable ? 'Already off' : app.action === 'uninstall' ? 'Uninstall' : 'Switch off'}
        </div>
      </div>
      <button
        onClick={() => onKeep(app)}
        disabled={disabled || !app.selectable}
        title="Protect this app: the cleaner stops offering it and refuses to remove it"
        className={`${LINK} shrink-0 mt-0.5`}
      >
        Keep
      </button>
    </li>
  )
}

function Group({ group, ...row }) {
  return (
    <section>
      <div className="flex items-baseline gap-2">
        <h2 className="text-sm font-semibold text-strong">{group.title}</h2>
        <span className="text-xs mono text-zinc-500">{group.apps.length}</span>
      </div>
      <p className="text-xs text-zinc-500 mt-0.5 mb-2 max-w-prose">{group.about}</p>
      <ul className="bg-card border border-main rounded-lg">
        {group.apps.map((app) => (
          <AppRow
            key={app.package}
            app={app}
            picked={row.picked.has(app.package)}
            onPick={row.onPick}
            onKeep={row.onKeep}
            disabled={row.disabled}
          />
        ))}
      </ul>
    </section>
  )
}

function ConfirmList({ title, note, list }) {
  if (!list.length) return null
  return (
    <div className="mt-4">
      <h3 className="text-xs font-semibold text-strong">{title}</h3>
      <p className="text-xs text-zinc-500 mt-0.5">{note}</p>
      <ul className="mt-2 border border-main rounded">
        {list.map((a) => (
          <li key={a.package} className="px-3 py-2 border-b border-main last:border-b-0 flex items-baseline gap-2">
            <span className="text-sm text-strong">{a.name}</span>
            <span className="text-[11px] mono text-zinc-500 break-all flex-1 min-w-0">{a.package}</span>
            <span className="text-xs mono text-[rgb(var(--text-secondary))] shrink-0">{fmtSize(a.size_bytes)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Confirm({ list, phone, working, onCancel, onConfirm }) {
  const cancel = useRef(null)
  useEffect(() => {
    cancel.current?.focus()
  }, [])
  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && !working && onCancel()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [working, onCancel])

  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="cleaner-confirm-title"
        className="bg-card border border-main rounded-lg w-full max-w-lg max-h-[85vh] flex flex-col"
      >
        <div className="p-5 overflow-y-auto">
          <h2 id="cleaner-confirm-title" className="text-base font-semibold text-strong">
            {actionLabel(list)} on {phone}?
          </h2>
          <ConfirmList
            title="Uninstall"
            note="The apps and what they saved on the phone are deleted. They only come back from their store."
            list={uninstalls(list)}
          />
          <ConfirmList
            title="Switch off"
            note="They came with the phone, so they stay on it but stop running. You can switch them back on from History."
            list={switchOffs(list)}
          />
        </div>
        <div className="px-5 py-4 border-t border-main flex justify-end gap-2">
          <button ref={cancel} onClick={onCancel} disabled={working} className={BUTTON}>
            Cancel
          </button>
          <button onClick={onConfirm} disabled={working} className={PRIMARY}>
            {working ? 'Working on the phone…' : actionLabel(list)}
          </button>
        </div>
      </div>
    </div>
  )
}

function Result({ result, onClose }) {
  const done = result.results.filter((r) => r.status === 'done')
  const rest = result.results.filter((r) => r.status !== 'done')
  const gone = uninstalls(done).length
  const off = switchOffs(done).length
  const said = [gone && `${apps(gone)} uninstalled`, off && `${apps(off)} switched off`].filter(Boolean)
  return (
    <div role="status" className="bg-card border border-main rounded-lg px-4 py-3 flex items-start gap-3">
      <div className="flex-1 min-w-0">
        <p className="text-sm font-medium text-strong">
          {said.length ? `${said.join(', ')}.` : 'Nothing changed on the phone.'}
          {gone > 0 && result.freed_bytes > 0 && ` ${fmtSize(result.freed_bytes)} freed.`}
        </p>
        {done.length > 0 && (
          <p className="text-xs text-[rgb(var(--text-secondary))] mt-1">
            {done.map((r) => r.name).join(', ')}. Checked on the phone afterwards.
          </p>
        )}
        {rest.map((r) => (
          <p key={r.package} className="text-xs text-err mt-1">
            {outcome(r)}: {r.name}. {r.detail}
          </p>
        ))}
      </div>
      <button onClick={onClose} className={LINK}>
        Close
      </button>
    </div>
  )
}

function History({ rows, onUndo, undoing }) {
  if (!rows.length) return null
  return (
    <section>
      <h2 className="text-sm font-semibold text-strong mb-2">History</h2>
      <ul className="bg-card border border-main rounded-lg">
        {rows.map((r) => (
          <li
            key={r.id}
            className="px-4 py-2.5 border-b border-main last:border-b-0 flex items-baseline gap-x-3 gap-y-1 flex-wrap"
          >
            <span className="text-xs mono text-zinc-500 w-24 shrink-0">{fmtDay(r.created_at)}</span>
            <span className="text-sm text-strong">{r.name}</span>
            <span className="text-[11px] mono text-zinc-500 break-all flex-1 min-w-[8rem]">{r.package}</span>
            <span className="text-xs text-[rgb(var(--text-secondary))]" title={r.detail || undefined}>
              {r.undone_at ? `Switched back on ${fmtDay(r.undone_at)}` : outcome(r)}
            </span>
            {r.can_undo && (
              <button onClick={() => onUndo(r)} disabled={!!undoing} className={LINK}>
                {undoing === r.id ? 'Switching on…' : 'Switch back on'}
              </button>
            )}
            {r.store_url && (
              <a href={r.store_url} target="_blank" rel="noreferrer" className={LINK}>
                Open its store page
              </a>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}

function Protected({ list, systemCount, onUnkeep, disabled }) {
  return (
    <details className="bg-card border border-main rounded-lg">
      <summary className="px-4 py-3 text-sm font-semibold text-strong cursor-pointer">
        Protected: never offered, and refused if asked
        <span className="text-xs mono font-normal text-zinc-500 ml-2">{list.length}</span>
      </summary>
      <ul className="border-t border-main">
        {list.map((a) => (
          <li
            key={a.package}
            className="px-4 py-2 border-b border-main last:border-b-0 flex items-baseline gap-x-3 gap-y-1 flex-wrap"
          >
            <span className="text-sm text-strong">{a.name}</span>
            <span className="text-[11px] mono text-zinc-500 break-all flex-1 min-w-[8rem]">{a.package}</span>
            <span className="text-xs text-[rgb(var(--text-secondary))]">{a.reason}</span>
            {a.kept_by_user && (
              <button onClick={() => onUnkeep(a)} disabled={disabled} className={LINK}>
                Stop protecting
              </button>
            )}
          </li>
        ))}
      </ul>
      <p className="px-4 py-3 border-t border-main text-xs text-zinc-500">
        {systemCount} more are parts of the phone's system with no icon. They are protected too.
      </p>
    </details>
  )
}

// ------------------------------------------------------------------- cleaner
/** Scan, pick, confirm, result, history for one phone. Give it `key={deviceId}`. */
export function Cleaner({ deviceId, autoScan = false }) {
  const [scan, setScan] = useState(null)
  const [picked, setPicked] = useState(new Set())
  const [busy, setBusy] = useState('') // '' | 'scan' | 'clean' | 'keep'
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState(null)
  const [result, setResult] = useState(null)
  const [history, setHistory] = useState([])
  const [undoing, setUndoing] = useState('')

  const loadHistory = useCallback(
    () =>
      call(onDevice(deviceId, '/history'))
        .then((r) => setHistory(r.history))
        .catch(() => {}),
    [deviceId]
  )

  /** Read the phone. `keepPicks` holds on to what the user ticked so far. */
  const runScan = useCallback(
    async (keepPicks = false) => {
      setBusy('scan')
      setError('')
      try {
        const found = await call(onDevice(deviceId, '/scan'))
        const offered = found.groups.flatMap((g) => g.apps).filter((a) => a.selectable)
        setScan(found)
        setPicked(
          (before) =>
            new Set(offered.filter((a) => (keepPicks ? before.has(a.package) : a.preselect)).map((a) => a.package))
        )
      } catch (e) {
        setError(e.message)
      } finally {
        setBusy('')
      }
    },
    [deviceId]
  )

  useEffect(() => {
    loadHistory()
    if (autoScan) runScan()
  }, [autoScan, loadHistory, runScan])

  const closeConfirm = useCallback(() => setConfirming(null), [])

  const pick = (pkg) =>
    setPicked((before) => {
      const next = new Set(before)
      if (!next.delete(pkg)) next.add(pkg)
      return next
    })

  const keep = async (app) => {
    setBusy('keep')
    setError('')
    try {
      await call('/keep', 'POST', { package: app.package, name: app.name })
      setScan((s) => ({
        ...s,
        groups: s.groups.map((g) => ({ ...g, apps: g.apps.filter((a) => a.package !== app.package) })),
        protected: [
          ...s.protected,
          { package: app.package, name: app.name, reason: 'You chose to keep it', kept_by_user: true },
        ].sort((a, b) => a.name.localeCompare(b.name)),
      }))
      setPicked((before) => new Set([...before].filter((p) => p !== app.package)))
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy('')
    }
  }

  const unkeep = async (app) => {
    setBusy('keep')
    try {
      await call(`/keep/${encodeURIComponent(app.package)}`, 'DELETE')
      await runScan(true)
    } catch (e) {
      setError(e.message)
      setBusy('')
    }
  }

  const clean = async () => {
    setBusy('clean')
    setError('')
    setResult(null)
    try {
      setResult(await call(onDevice(deviceId, '/clean'), 'POST', { packages: confirming.map((a) => a.package) }))
      setConfirming(null)
      loadHistory()
      await runScan()
    } catch (e) {
      setConfirming(null)
      setError(e.message)
      setBusy('')
      loadHistory()
    }
  }

  const undo = async (row) => {
    setUndoing(row.id)
    setError('')
    try {
      await call(onDevice(deviceId, `/history/${row.id}/undo`), 'POST')
      await loadHistory()
      if (scan) await runScan(true)
    } catch (e) {
      setError(e.message)
    } finally {
      setUndoing('')
    }
  }

  const groups = scan ? scan.groups.filter((g) => g.apps.length) : []
  const chosen = groups.flatMap((g) => g.apps).filter((a) => picked.has(a.package))

  return (
    <div className="flex flex-col gap-6 max-w-5xl">
      <div className="flex items-start gap-4 flex-wrap">
        <div className="flex-1 min-w-[16rem]">
          {scan ? (
            <>
              <p className="text-sm text-strong">
                {scan.app_count} apps on {scan.model}. {fmtSize(scan.free_bytes)} free of{' '}
                {fmtSize(scan.total_bytes)}.
              </p>
              <p className="text-xs text-zinc-500 mt-1">
                Scanned {new Date(scan.scanned_at * 1000).toLocaleTimeString()}.
                {scan.record_since && ` The phone has kept a record of app use since ${fmtDay(scan.record_since)}.`}
              </p>
            </>
          ) : (
            <p className="text-sm text-[rgb(var(--text-secondary))]">
              {busy === 'scan'
                ? 'Reading the phone. This takes about ten seconds and does not touch its screen.'
                : 'The scan only reads. Nothing is removed until you confirm a list.'}
            </p>
          )}
        </div>
        <button onClick={() => runScan(!!scan)} disabled={!!busy} className={scan ? BUTTON : PRIMARY}>
          {busy === 'scan' ? 'Scanning…' : scan ? 'Scan again' : 'Scan this phone'}
        </button>
      </div>

      {error && (
        <p role="alert" className="text-sm text-err">
          {error}
        </p>
      )}
      {result && <Result result={result} onClose={() => setResult(null)} />}

      {scan && groups.length === 0 && (
        <p className="text-sm text-[rgb(var(--text-secondary))]">Nothing to suggest: every app is in use, protected or switched off.</p>
      )}
      {groups.map((g) => (
        <Group key={g.key} group={g} picked={picked} onPick={pick} onKeep={keep} disabled={!!busy} />
      ))}

      {chosen.length > 0 && (
        <div className="sticky bottom-0 z-10 bg-card-alt border border-main rounded-lg px-4 py-3 flex items-center gap-3 flex-wrap">
          <span className="text-sm text-strong flex-1 min-w-[10rem]">
            {apps(chosen.length)} ticked
            {total(uninstalls(chosen)) > 0 && `, about ${fmtSize(total(uninstalls(chosen)))} to free`}
          </span>
          <button onClick={() => setPicked(new Set())} disabled={!!busy} className={BUTTON}>
            Untick all
          </button>
          <button onClick={() => setConfirming(chosen)} disabled={!!busy} className={PRIMARY}>
            Review the list
          </button>
        </div>
      )}

      <History rows={history} onUndo={undo} undoing={undoing || (busy ? 'busy' : '')} />
      {scan && (
        <Protected
          list={scan.protected}
          systemCount={scan.system_count}
          onUnkeep={unkeep}
          disabled={!!busy}
        />
      )}

      {confirming && (
        <Confirm
          list={confirming}
          phone={scan.model}
          working={busy === 'clean'}
          onCancel={closeConfirm}
          onConfirm={clean}
        />
      )}
    </div>
  )
}

function WeeklyCheck() {
  const [on, setOn] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    api
      .getExtensionConfig(SLUG)
      .then((r) => setOn([true, 'true', '1', 1].includes(r.config?.weekly_check)))
      .catch((e) => setError(e.message))
  }, [])

  const change = async (e) => {
    const next = e.target.checked
    setError('')
    try {
      await api.updateExtensionConfig(SLUG, { weekly_check: next })
      setOn(next)
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="max-w-5xl">
      <label className="inline-flex items-start gap-2">
        <input
          type="checkbox"
          checked={!!on}
          disabled={on === null}
          onChange={change}
          className="mt-0.5 w-4 h-4 accent-emerald-600"
        />
        <span>
          <span className="block text-sm text-strong">Check every week</span>
          <span className="block text-xs text-zinc-500">
            Sends a DeviceKit notification when a new app installed itself on a connected phone. It never removes
            anything.
          </span>
        </span>
      </label>
      {error && <p className="text-xs text-err mt-1">{error}</p>}
    </div>
  )
}

/** NodeDetail tab, mounted into the `node-detail.tabs` slot; receives `deviceId` from the host. */
export function CleanerTab({ deviceId }) {
  return (
    <div className="bg-card-alt border border-main rounded-xl">
      <div className="px-6 py-4 border-b border-main">
        <span className="text-[10px] font-bold text-zinc-500 uppercase tracking-widest">Cleaner</span>
      </div>
      <div className="p-6">
        <Cleaner key={deviceId} deviceId={deviceId} />
      </div>
    </div>
  )
}

/** Full page mounted at /x/cleaner: pick a phone, then scan and clean it. */
export function CleanerPage() {
  const [devices, setDevices] = useState(null)
  const [deviceId, setDeviceId] = useState('')
  const [error, setError] = useState('')

  const load = useCallback(() => {
    setError('')
    return call('/devices')
      .then((r) => {
        setDevices(r.devices)
        setDeviceId((now) =>
          r.devices.some((d) => d.device_id === now) ? now : r.devices[0]?.device_id || ''
        )
      })
      .catch((e) => setError(e.message))
  }, [])
  useEffect(() => {
    load()
  }, [load])

  return (
    <div className="flex-1 flex flex-col overflow-hidden">
      <header className="h-14 border-b border-main flex items-center px-8 bg-body shrink-0 gap-3">
        <span className="text-sm font-semibold text-strong">Cleaner</span>
        <div className="flex-1" />
        {devices?.length > 0 && (
          <select
            aria-label="Phone"
            value={deviceId}
            onChange={(e) => setDeviceId(e.target.value)}
            className="min-w-0 bg-body border border-main rounded px-3 py-1.5 text-xs text-strong focus:outline-none focus:border-border-alt"
          >
            {devices.map((d) => (
              <option key={d.device_id} value={d.device_id}>
                {devices.filter((o) => o.name === d.name).length > 1 ? `${d.name} ${d.device_id}` : d.name}
              </option>
            ))}
          </select>
        )}
      </header>

      <div className="flex-1 overflow-y-auto">
        <div className="p-8 flex flex-col gap-6">
          <p className="text-sm text-[rgb(var(--text-secondary))] max-w-prose">
            Finds apps you probably don't want and removes the ones you tick. It is not an antivirus and does not look
            for malware.
          </p>
          {error && (
            <p role="alert" className="text-sm text-err">
              {error}
            </p>
          )}
          {devices?.length === 0 && (
            <div className="text-sm text-[rgb(var(--text-secondary))]">
              <p>No phone is connected. Plug one in with USB debugging on.</p>
              <button onClick={load} className={`${BUTTON} mt-3`}>
                Look again
              </button>
            </div>
          )}
          {deviceId && <Cleaner key={deviceId} deviceId={deviceId} autoScan />}
          <WeeklyCheck />
        </div>
      </div>
    </div>
  )
}
