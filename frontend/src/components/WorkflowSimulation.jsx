import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { api } from '../api'

const field = 'block w-full mt-1 bg-body rounded border border-border-alt px-2 py-1.5'
const button = 'rounded border border-border-alt px-3 py-1.5 text-xs hover:bg-hover disabled:opacity-50'

export default function WorkflowSimulation({ id, graph, steps, onClose }) {
  const dialog = useRef(null)
  const [target, setTarget] = useState('')
  const [trigger, setTrigger] = useState('{}')
  const [samples, setSamples] = useState({})
  const [sampleId, setSampleId] = useState('')
  const [sampleText, setSampleText] = useState('{"out": null}')
  const [sampleKind, setSampleKind] = useState('ports')
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [cases, setCases] = useState([])
  const [caseId, setCaseId] = useState('')
  const [caseNode, setCaseNode] = useState(null)
  const [useEarlier, setUseEarlier] = useState(true)
  const [name, setName] = useState('')
  const lastTest = useRef(null)
  const nodes = graph?.nodes || (steps || []).map((s, i) => ({...s, id: s.id || 'step_' + i}))

  useEffect(() => {
    const element = dialog.current
    element.showModal()
    return () => element.close()
  }, [])

  useEffect(() => {
    let active = true
    if (id) api.listWorkflowSamples(id).then(data => { if (active) setCases(data.cases) })
      .catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [id])

  function editSample(nodeId, saved = samples) {
    const sample = saved[nodeId]
    const kind = sample && 'error' in sample ? 'error' : 'ports'
    setSampleId(nodeId)
    setSampleKind(kind)
    setSampleText(kind === 'error' ? sample.error : JSON.stringify(sample?.ports || { out: null }, null, 2))
  }

  function fixtures() {
    if (!sampleId) return samples
    const entry = sampleKind === 'ports' ? { ports: JSON.parse(sampleText) } : { error: sampleText }
    return { ...samples, [sampleId]: entry }
  }

  async function loadCase(value) {
    setBusy(true)
    setError('')
    try {
      const scenario = value ? (await api.getWorkflowSample(id, value)).scenario : {}
      setTarget(scenario.node_id || '')
      setCaseNode(scenario.node_id || null)
      setUseEarlier(true)
      setTrigger(JSON.stringify('trigger' in scenario ? scenario.trigger : {}, null, 2))
      setSamples(scenario.samples || {})
      editSample('', {})
      setCaseId(value)
      setName('')
      setResult(null)
    } catch (e) { setError(e.message) } finally { setBusy(false) }
  }

  async function saveCase() {
    setBusy(true)
    setError('')
    try {
      const saved = await api.saveWorkflowSample(id, { ...lastTest.current, name })
      setCases(list => [...list, saved])
      setCaseId(saved.id)
      setCaseNode(lastTest.current.node_id || null)
      setName('')
    } catch (e) { setError(e.message) } finally { setBusy(false) }
  }

  async function deleteCase() {
    if (!window.confirm('Delete this saved test case?')) return
    setBusy(true)
    try {
      await api.deleteWorkflowSample(id, caseId)
      setCases(list => list.filter(item => item.id !== caseId))
      setCaseId('')
      setResult(null)
    } catch (e) { setError(e.message) } finally { setBusy(false) }
  }

  async function run(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const actions = fixtures()
      const focus = Boolean(caseId && !caseNode && target && useEarlier)
      const data = { ...(graph ? { graph } : { steps }), node_id: focus ? null : target || null,
        ...(focus ? {through_node:target} : {}),
        trigger: JSON.parse(trigger), samples: actions }
      const report = await api.simulateAutomation(id, caseId ? { ...data, case_id: caseId } : data)
      lastTest.current = data
      setSamples(actions)
      setResult(report)
      if (report.required_sample) editSample(report.required_sample, actions)
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  const choices = nodes.map(n => <option key={n.id} value={n.id}>{n.label || n.type} · {n.id}</option>)
  return <dialog ref={dialog} aria-labelledby="simulation-title" onCancel={onClose}
    className="m-auto w-[95vw] max-w-2xl max-h-[90dvh] overflow-auto rounded-xl border border-border-alt bg-card p-0 text-strong backdrop:bg-black/70">
    <header className="flex items-center justify-between border-b border-main p-4">
      <h2 id="simulation-title" className="text-sm font-semibold">Test with sample data</h2>
      <button type="button" onClick={onClose} aria-label="Close simulation"><X size={18}/></button>
    </header>
    <form onSubmit={run} className="space-y-3 p-4 text-sm">
      <p>Test the draft on this host. Actions use the results you supply. Your phone stays idle.</p>
      <fieldset disabled={busy} className="space-y-3 min-w-0">
      {id && <label className="block">Saved test case<select className={field} value={caseId} onChange={e => loadCase(e.target.value)}>
        <option value="">New test case</option>{cases.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select></label>}
      <label className="block">What to test<select className={field} value={target} onChange={e => {setTarget(e.target.value); setResult(null)}}>
        <option value="">Whole workflow</option>{choices}</select></label>
      {caseId && !caseNode && target && <label className="flex items-center gap-2">
        <input type="checkbox" checked={useEarlier} onChange={e=>{setUseEarlier(e.target.checked);setResult(null)}}/>
        Use earlier results from this saved case
      </label>}
      <label className="block">{target && !(caseId && !caseNode && useEarlier) ? 'Step input (JSON)' : 'Trigger input (JSON)'}
        <textarea rows="2" className={field + ' font-mono'} value={trigger} onChange={e => {setTrigger(e.target.value); setResult(null)}}/></label>
      <label className="block">Sample action<select className={field} value={sampleId} onChange={e => {
        try {
          const saved = fixtures()
          setSamples(saved)
          editSample(e.target.value, saved)
          setError('')
        } catch (err) { setError(err.message) }
      }}>
        <option value="">Choose when the test asks</option>{choices}</select></label>
      {sampleId && <fieldset className="space-y-2">
        <legend className="sr-only">Sample result</legend>
        <label>Result type<select className={field} value={sampleKind} onChange={e => {
          setResult(null)
          setSampleKind(e.target.value)
          setSampleText(e.target.value === 'ports' ? '{"out": null}' : 'Sample action failed')
        }}><option value="ports">Output ports (JSON)</option><option value="error">Action failure</option></select></label>
        <label className="block">{sampleKind === 'ports' ? 'Sample output ports' : 'Sample error'}
          <textarea className={field + ' font-mono'} rows="3" value={sampleText} onChange={e => {setSampleText(e.target.value); setResult(null)}}/></label>
      </fieldset>}
      {error && <p role="alert" className="text-amber-500">{error}</p>}
      <button type="submit" disabled={busy} className={button}>{busy ? 'Testing…' : 'Run sample test'}</button>
      {caseId && <button type="button" className={button + ' ml-2'} onClick={deleteCase}>Delete test case</button>}
      {result && <section aria-live="polite" className="border-t border-main pt-3">
        <h3 className="font-semibold">Simulation {result.status}</h3>
        {result.context_steps != null && <p>Replayed {result.context_steps} earlier sample {result.context_steps === 1 ? 'step' : 'steps'}.</p>}
        {result.comparison && <p>{result.comparison.matches ? 'Matches saved results' :
          'Changed steps · ' + result.comparison.changed_nodes.join(', ')}</p>}
        {result.message && <p>{result.message}</p>}
        <ol>{result.trace.map(step => <li key={step.node_id} className="border-b border-main py-2">
          <details><summary className="cursor-pointer">{step.label} · {step.status}{step.source === 'sample' ? ' · sample action' : ''}</summary>
            <pre className="max-h-52 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify({
              inputs: step.inputs, parameters: step.parameters, ports: step.ports,
              reason: step.error || (['skipped', 'blocked'].includes(step.status) ? step.output : undefined),
            }, null, 2)}</pre>
          </details></li>)}</ol>
        {id && result.status !== 'blocked' && result.context_steps == null && <div className="mt-3 space-y-2">
          <label className="block">New case name<input className={field} maxLength={80} value={name}
            onChange={e => setName(e.target.value)} placeholder="Already saved item"/></label>
          <button type="button" disabled={!name.trim()} onClick={saveCase} className={button}>Save test case</button>
        </div>}
      </section>}
      </fieldset>
    </form>
  </dialog>
}
