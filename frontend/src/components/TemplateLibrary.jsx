import React, { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Check, ChevronRight, Cpu, FileStack, MessageSquare, Monitor, Play, Plus,
  ScanText, ShieldCheck, X,
} from 'lucide-react'
import { api } from '../api'

const icons = { Host: Monitor, 'Device agent': Cpu, 'Device screen': ScanText, 'WhatsApp Business': MessageSquare }
const secondary = 'text-[rgb(var(--text-secondary))]'
const button = 'rounded-md px-3 py-2 text-xs font-semibold inline-flex items-center justify-center gap-2 disabled:opacity-50'

function Review({ entry, onRun, onInstall, busy, setBusy }) {
  const navigate = useNavigate()
  const [inputs, setInputs] = useState(() => Object.fromEntries(
    Object.entries(entry.inputs).map(([key, field]) => [key, field.default])
  ))
  const [plan, setPlan] = useState(null)
  const [error, setError] = useState('')
  const [revision, refresh] = useState(0)
  const [installed, setInstalled] = useState(null)

  useEffect(() => {
    const controller = new AbortController()
    const timer = setTimeout(async () => {
      try {
        const result = await api.previewTemplate(entry.slug, inputs, controller.signal)
        if (!controller.signal.aborted) setPlan(result)
      } catch (err) {
        if (!controller.signal.aborted) setError(err.message)
      }
    }, 140)
    return () => { clearTimeout(timer); controller.abort() }
  }, [entry.slug, inputs, revision])

  function resetReview() {
    setInstalled(null)
    setError('')
    setPlan(null)
    refresh((n) => n + 1)
  }

  async function install() {
    setBusy(true)
    try {
      const result = await api.installTemplate(entry.slug, inputs, plan.fingerprint)
      setInstalled(result)
      onInstall()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const doc = plan?.automation || entry.automation
  const steps = doc.graph?.nodes || doc.steps
  const id = installed?.id || plan?.existing_id
  const ready = plan && !error && !plan.blockers.length
  const deviceArg = entry.slug === 'tunotica-edition-check' ? '' : entry.target === 'Host' ? ' --device worker-check'
    : entry.target === 'WhatsApp Business' ? '' : ' --device SERIAL'
  const packaged = Boolean(document.querySelector('meta[name="devicekit-api"][content="/api"]'))
  const adminCommand = packaged ? '.\\DeviceKit.cmd remote' : '.\\backend\\.venv\\Scripts\\python.exe .\\backend\\template_host.py'

  return (
    <section aria-label="Template preview" className="flex flex-col min-w-0">
      <div className="flex-1 space-y-5 p-5 sm:p-6">
        <div>
          <div className={`text-xs flex gap-2 items-center ${secondary}`}>
            <span>{entry.target}</span><span aria-hidden>·</span>
            <span className="font-mono">v{entry.version}</span>
          </div>
          <h3 className="mt-2 text-xl font-semibold tracking-tight">{doc.name}</h3>
          <p className={`mt-2 text-sm leading-relaxed ${secondary}`}>{doc.description}</p>
          {entry.target === 'WhatsApp Business' && <p className="mt-2 text-xs leading-relaxed text-warn">
            This rehearsal leaves the daily schedule unchanged. That schedule can still publish if its dry-run switch is off.
          </p>}
        </div>
        {Object.keys(entry.inputs).length > 0 && (
          <div className="flex gap-3 flex-wrap">
            {Object.entries(entry.inputs).map(([key, field]) => (
              <label key={key} className={`block text-xs font-medium ${field.type === 'integer' ? 'w-28' : 'flex-1 min-w-40'}`}>
                {field.label}
                {field.type === 'choice' ? <select value={inputs[key]} disabled={busy}
                  onChange={e => { resetReview(); setInputs({ ...inputs, [key]: e.target.value }) }}
                  className="mt-1.5 block w-full rounded border border-border-alt bg-body p-2 text-sm font-normal focus:border-accent">
                  {field.options.map(value => <option key={value}>{value}</option>)}
                </select> : <input type={field.type === 'integer' ? 'number' : 'text'} value={inputs[key]}
                  disabled={busy} min={field.minimum} max={field.maximum} maxLength={field.maxLength}
                  onChange={(e) => {
                    const raw = e.target.value
                    resetReview()
                    setInputs({ ...inputs, [key]: field.type === 'integer' && raw ? Number(raw) : raw })
                  }}
                  className="mt-1.5 block w-full rounded border border-border-alt bg-body p-2 text-sm font-normal focus:border-accent" />}
              </label>
            ))}
          </div>
        )}
        <div className="border-t border-main pt-4">
          <h4 className="text-sm font-semibold mb-3">{doc.graph ? 'Workflow nodes' : 'Steps'}</h4>
          <ol className="space-y-3">
            {steps.map((step, i) => (
              <li key={i} className="flex items-start gap-3 text-sm">
                <span className={`text-xs font-mono border border-border-alt rounded px-1.5 py-0.5 ${secondary}`}>
                  {String(i + 1).padStart(2, '0')}
                </span>
                <div className="min-w-0">
                  <span>{step.label || step.type.replaceAll('_', ' ')}</span>
                  {plan && Object.keys(step.config).length > 0 && (
                    <div className={`mt-1 flex flex-wrap gap-x-3 gap-y-1 font-mono text-xs ${secondary}`}>
                      {Object.entries(step.config).map(([key, value]) => (
                        <span className="break-all" key={key}>{key} = {String(value)}</span>
                      ))}
                    </div>
                  )}
                </div>
              </li>
            ))}
          </ol>
        </div>
        {ready && id && plan.remote_eligible && (
          <details className={`text-xs ${secondary}`}>
            <summary className="cursor-pointer font-medium">Optional host approval</summary>
            <p className="my-2 leading-relaxed">On the initialized host, run this from {packaged ? 'the installed host folder' : 'the repository root'} to approve this copy for a client grant.{deviceArg.endsWith('SERIAL') && ' Replace SERIAL with the device serial.'}</p>
            <code className="block break-all select-all bg-body text-strong p-3 rounded">
              {adminCommand + ' approve-installed ' + entry.slug + ' ' + id + ' ' + plan.fingerprint + deviceArg}
            </code>
          </details>
        )}
      </div>
      <div className="border-t border-main p-5 space-y-3">
        <div role="status" className="text-xs">
          {error || plan?.blockers.length ? (
            <div className="space-y-2">
              <p className="text-warn">{error || plan.blockers.join(' ')}</p>
              <button onClick={resetReview} className="underline">Check again</button>
            </div>
          ) : !plan ? <span className={secondary}>Checking template…</span> : id ? (
            <span className="inline-flex gap-2 items-center text-ok"><Check size={15} />
              {installed?.created ? 'Added to Automations' : 'Matching copy in Automations'}
            </span>
          ) : (
            <span className={`inline-flex gap-2 items-start ${secondary}`}><ShieldCheck size={16} className="shrink-0" />
              Creates a manual copy. No schedule, webhook or remote access is added.
            </span>
          )}
        </div>
        <div className="flex gap-2 justify-end">
          {ready && id ? (
            <>
              <button onClick={() => navigate(`/automations/${id}/${doc.graph ? 'graph' : 'edit'}`)}
                className={`${button} border border-border-alt hover:bg-hover`}>Edit copy</button>
              <button onClick={() => onRun({ ...doc, id, host_only: plan.host_only, fingerprint: plan.fingerprint })} className={`${button} bg-accent-dim text-white`}>
                <Play size={14} /> Run locally
              </button>
            </>
          ) : (
            <button onClick={install} disabled={!ready || busy} className={`${button} bg-accent-dim text-white`}>
              <Plus size={15} /> {busy ? 'Adding…' : 'Add to Automations'}
            </button>
          )}
        </div>
      </div>
    </section>
  )
}

export default function TemplateLibrary({ onClose, onRun, onInstall, onBrowse }) {
  const modal = useRef(null)
  const [entries, setEntries] = useState([])
  const [index, setIndex] = useState(0)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    const dialog = modal.current
    dialog.showModal()
    api.getAutomationTemplates().then(({ templates }) => {
      if (!templates?.length) throw new Error('No templates returned. Check your backend version.')
      setEntries(templates)
    }).catch((err) => setError(err.status === 404 ? 'Restart the updated DeviceKit backend to load the catalog.' : err.message))
    return () => dialog.close()
  }, [])
  return (
    <dialog ref={modal} aria-labelledby="library-title"
      onCancel={(e) => { e.preventDefault(); if (!busy) onClose() }}
      className="m-auto w-[94vw] max-w-3xl max-h-[90dvh] p-0 bg-card border border-border-alt rounded-xl text-strong shadow-xl backdrop:bg-black/70">
      <header className="sticky top-0 z-10 bg-card border-b border-main flex items-center justify-between py-3 px-5">
        <h2 id="library-title" className="flex items-center gap-2 font-semibold text-sm"><FileStack size={18} /> Automation templates</h2>
        {onBrowse && <button disabled={busy} className="ml-auto mr-3 text-xs underline" onClick={onBrowse}>Browse versioned packages</button>}
        <button className="hover:bg-hover rounded p-1.5" disabled={busy} onClick={onClose} aria-label="Close templates"><X size={18} /></button>
      </header>
      {!entries.length ? <p className="p-6 text-sm" role="status">{error || 'Loading templates…'}</p> : (
        <div className="sm:grid sm:grid-cols-[225px_minmax(0,1fr)] sm:min-h-[400px]">
          <nav aria-label="Bundled templates" className="bg-card-alt border-b sm:border-r sm:border-b-0 border-main p-3">
            <select className="sm:hidden bg-card w-full rounded border border-main p-2 text-sm"
              value={index} disabled={busy} aria-label="Choose a template" onChange={(e) => setIndex(Number(e.target.value))}>
              {entries.map((item, i) => <option key={item.slug} value={i}>{item.automation.name}</option>)}
            </select>
            <div className="hidden sm:block space-y-1">
              <p className={`px-2 pt-1 pb-2 text-xs ${secondary}`}>Included with DeviceKit</p>
              {entries.map((item, i) => {
                const Icon = icons[item.target] || FileStack
                return <button key={item.slug} disabled={busy} aria-current={i === index}
                  className={`flex w-full gap-2.5 text-left items-center p-2.5 rounded-md text-xs font-medium ${i === index ? 'bg-accent/15' : 'hover:bg-hover'}`}
                  onClick={() => setIndex(i)}>
                  <Icon size={16} className={`shrink-0 ${i === index ? 'text-accent' : secondary}`} />
                  {item.automation.name}
                  {i === index && <ChevronRight size={14} className="ml-auto shrink-0 text-accent" />}
                </button>
              })}
            </div>
          </nav>
          <Review key={index} entry={entries[index]} {...{ onInstall, onRun, busy, setBusy }} />
        </div>
      )}
    </dialog>
  )
}
