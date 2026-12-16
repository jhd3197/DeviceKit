import { useEffect, useState } from 'react'
import { api } from '../api'

const field = 'block mt-1 w-full rounded-md border border-border-alt bg-body px-2 py-2'
const button = 'inline-flex rounded-md border border-border-alt px-3 py-2 font-semibold hover:bg-hover disabled:opacity-50'
const makeSlug = name => name.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)

export default function TemplateTransfer({ initialId, items, run, reload, install }) {
  const initial = items.find(i => i.id === initialId && i.kind === 'template')
  const [mode, setMode] = useState(initial ? 'export' : 'browse')
  const [packages, setPackages] = useState([])
  const [selected, setSelected] = useState(initialId?.startsWith('devicekit/') ? initialId : '')
  const [listError, setListError] = useState('')
  const source = initial?.history[initial.selected - 1]
  const [itemId, setItemId] = useState(initial?.id || '')
  const [revision, setRevision] = useState(initial?.selected || 1)
  const [release, setRelease] = useState(source?.origin?.release || initial?.selected || 1)
  const [slug, setSlug] = useState(source?.origin?.slug || makeSlug(source?.name || ''))
  const [file, setFile] = useState(null)
  const [preview, setPreview] = useState(null)
  const [download, setDownload] = useState('')
  const [imported, setImported] = useState(null)
  const item = items.find(i => i.id === itemId)
  const templates = items.filter(i => i.kind === 'template')
  const bundle = mode === 'import' ? file : preview?.bundle
  const packageKey = entry => [entry.source, entry.slug, entry.release].join('/')
  const entry = packages.find(p => packageKey(p) === selected)
  const packageInput = p => ({source:p.source, slug:p.slug, release:p.release, sha256:p.sha256})

  useEffect(() => {
    if (mode !== 'browse') return
    let active = true
    setListError('')
    api.templatePackages().then(result => { if (active) setPackages(result.packages) })
      .catch(err => { if (active) setListError(err.message) })
    return () => {active = false}
  }, [mode])

  useEffect(() => {
    if (mode !== 'export' || !preview?.bundle) {setDownload(''); return}
    const url = URL.createObjectURL(new Blob([JSON.stringify(preview.bundle, null, 2)], { type: 'application/json' }))
    setDownload(url)
    return () => URL.revokeObjectURL(url)
  }, [mode, preview])

  function reset() {
    setPreview(null)
    setImported(null)
  }

  function selectItem(id) {
    const chosen = templates.find(i => i.id === id)
    setItemId(id)
    const version = chosen?.selected || 1
    setRevision(version)
    const source = chosen?.history[version - 1]
    setSlug(source?.origin?.slug || makeSlug(source?.name || ''))
    setRelease(source?.origin?.release || version)
    reset()
  }

  function readFile(chosen) {
    reset()
    setFile(null)
    if (!chosen) return
    run(async () => {
      if (chosen.size > 512 * 1024) throw new Error('Choose a template file under 512 KiB.')
      const parsed = JSON.parse(await chosen.text())
      if (!parsed || !/^devicekit-template\/[1-6]$/.test(parsed.format)) throw new Error('Choose a DeviceKit template package.')
      setFile(parsed)
      setPreview(await api.phoneTask('import-bundle', { bundle: parsed }))
    })
  }

  return <div className="space-y-4">
    <label className="block">Operation<select aria-label="Transfer operation" className={field} value={mode} onChange={e => {
      setMode(e.target.value); setFile(null); setSelected(''); reset()
    }}><option value="browse">Browse versioned packages</option><option value="export">Export package</option><option value="import">Import package file</option></select></label>
    {mode === 'browse' ? <>
      {listError && <p role="alert">{listError}</p>}
      <label className="block">Package release<select aria-label="Package release" className={field} value={selected}
        onChange={event => {reset(); setSelected(event.target.value)}}>
        <option value="">Choose a versioned package</option>
        {packages.map(p => <option key={packageKey(p)} value={packageKey(p)}>{p.name} · r{p.release} · {p.source}</option>)}
      </select></label>
      {entry && <>
        <p>Source · {entry.source} · {entry.slug} release {entry.release}</p>
        <p className="break-all">SHA-256 · {entry.sha256}</p>
        <p>Actions · {entry.actions.join(', ')}</p>
        {entry.drivers.map(driver => <p key={driver.slug+driver.version}>Requires {driver.slug} {driver.version} · {driver.permissions.join(', ')}</p>)}
        {entry.child_packages.map(child => <p key={child.slug+child.sha256}>Uses {child.slug} release {child.release}</p>)}
        {entry.compatibility ? <p role="status">{entry.compatibility}</p> :
          <button className={button} onClick={() => run(async () =>
            setPreview(await api.phoneTask('import-package', packageInput(entry))))}>Review release</button>}
      </>}
    </> : mode === 'export' ? <>
      <label className="block">Template to export<select aria-label="Template to export" className={field} value={itemId} onChange={e => selectItem(e.target.value)}>
        <option value="">Choose a private template</option>
        {templates.map(i => <option key={i.id} value={i.id}>{i.history[i.selected - 1].name}</option>)}
      </select></label>
      {item && <>
        <label className="block">Template version<select className={field} value={revision} onChange={e => {
          setRevision(Number(e.target.value)); reset()
        }}>{item.history.map((_, i) => <option key={i} value={i + 1}>v{i + 1}</option>)}</select></label>
        <div className="grid gap-3 sm:grid-cols-[1fr_8rem]">
          <label>Package name<input className={field} value={slug} onChange={e => {setSlug(e.target.value); reset()}} maxLength={64}/></label>
          <label>Release number<input className={field} type="number" min="1" max="1000000" value={release}
            onChange={e => {setRelease(e.target.value); reset()}}/></label>
        </div>
        <button className={button} onClick={() => run(async () => setPreview(await api.phoneTask('export-bundle', {
          item: itemId, version: revision, slug, release: Number(release),
        })))}>Preview package</button>
      </>}
    </> : <label className="block">Template file<input aria-label="Template file" type="file" accept=".json,application/json"
      className={field} onChange={e => readFile(e.target.files[0])}/></label>}
    {bundle && <details open className="rounded-md border border-main bg-body p-3">
      <summary>Package contents</summary>
      <pre aria-label="Package JSON" className="max-h-60 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(bundle, null, 2)}</pre>
    </details>}
    {preview && <p className="break-all"><strong>SHA-256</strong> {preview.sha256 || preview.origin.sha256}</p>}
    {mode === 'export' && download && <a className={button} href={download}
      download={slug + '-r' + release + '.devicekit.json'}>Download package</a>}
    {mode !== 'export' && preview && <>
      {bundle?.recipe?.account_role==='reader-profile' && <p>Requires a locally bound Reader profile.</p>}
      {Object.entries(preview.local_driver_builds || {}).map(([driver, build]) =>
        <p key={driver} className="break-all">Installed {driver} · <code>{build}</code></p>)}
      <p>{preview.existing ? 'Already in this workspace as v' + preview.existing :
        'Import as private template v' + preview.revision} · {preview.layouts_verified} verified layouts</p>
      {preview.before && <p>Previous package release · {preview.before.release}</p>}
      {!!preview.cases_verified?.length && <p>Passing sample cases · {preview.cases_verified.join(', ')}</p>}
      {!!preview.recorded_controls?.length && <ul aria-label="Recorded Android controls" className="space-y-1">
        {preview.recorded_controls.map(control=><li key={control.step} className="break-all">
          Tap <code>{control.resource}</code> · Android app version code {control.version_code}
        </li>)}
      </ul>}
      {imported ? <button className={button} onClick={() => install(imported.id)}>Open imported template</button> :
        <button className={button} onClick={() => run(async () => {
          const op = mode === 'browse' ? 'import-package' : 'import-bundle'
          const input = mode === 'browse' ? packageInput(entry) : {bundle:file}
          setImported(await api.phoneTask(op, { ...input, commit: true, fingerprint: preview.fingerprint }))
          await reload()
        })}>Import release</button>}
    </>}
  </div>
}
