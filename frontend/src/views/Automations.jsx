import React, { useState, useEffect, useCallback } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  Plus,
  Play,
  Pencil,
  Trash2,
  X,
  Clock,
  CheckCircle,
  XCircle,
  Loader,
  Upload,
  Timer,
  Pause,
  Lightbulb,
  HeartPulse,
  Workflow,
  FileStack,
} from 'lucide-react'
import { api } from '../api'
import {newUuid} from '../uuid'
import TemplateLibrary from '../components/TemplateLibrary'
import PhoneTasks from '../components/PhoneTasks'
import { ScanLine } from 'lucide-react'

const assignedPhone = a => a.phone_assignment?.device || a.template_source?.device
const eligibleDevices = (devices, copy) => (devices || []).filter(d =>
  !assignedPhone(copy) || d.device_id === assignedPhone(copy))

const hostOnly = (a) => a.host_only || (!assignedPhone(a) && !a.graph && a.steps?.length > 0 && a.steps.every(s => s.type === 'wait'))
const stepCount = (a) => a.graph ? `${a.graph.nodes?.length || 0} nodes` : `${a.steps?.length || 0} steps`

function WorkflowReceipts({operations}) {
  if (!operations) return '—'
  const {last_live:live, last_rehearsal:rehearsal, last_verified:verified, review, approval} = operations
  if (!live && !rehearsal && !verified && !review && !approval) return 'No runs yet'
  const receipt = (run, label) => run && <Link className="block hover:underline" to={'/automations/runs/' + run.id}>
    {label} · {run.status}</Link>
  return <>
    {receipt(live, 'Live')}{receipt(rehearsal, 'Rehearsal')}
    {verified && <Link className="block text-emerald-400 hover:underline" to={'/automations/runs/' + verified.run_id}>Verified · {verified.action}</Link>}
    {review && <Link className="block text-amber-400 hover:underline" to={'/automations/runs/' + review.id}>{review.count} awaiting review</Link>}
    {approval && <Link className="block text-amber-400 hover:underline" to={'/automations/approvals/' + approval.id}>{approval.count} awaiting approval</Link>}
  </>
}

export default function Automations() {
  const navigate = useNavigate()
  const [automations, setAutomations] = useState([])
  const [runs, setRuns] = useState([])
  const [schedules, setSchedules] = useState([])
  const [filter, setFilter] = useState('')
  const [attentionOnly, setAttentionOnly] = useState(false)
  const [loading, setLoading] = useState(true)
  const [library, setLibrary] = useState(false)
  const [tasks, setTasks] = useState(false)
  const [scheduleError, setScheduleError] = useState('')
  const [importError, setImportError] = useState('')
  const [runError, setRunError] = useState('')
  const [requestId, setRequestId] = useState('')
  const [rehearsal, setRehearsal] = useState(null)
  const [testStep, setTestStep] = useState('')

  // Run dialog state
  const [runDialog, setRunDialog] = useState(null) // automation object or null
  const [devices, setDevices] = useState([])
  const [selectedDevice, setSelectedDevice] = useState('')
  const [launching, setLaunching] = useState(false)
  const [selfHeal, setSelfHeal] = useState(false)

  // Schedule dialog state
  const [scheduleDialog, setScheduleDialog] = useState(null) // automation object or null
  const [schedDevices, setSchedDevices] = useState([])
  const [schedDevice, setSchedDevice] = useState('')
  const [schedInterval, setSchedInterval] = useState(60)
  const [creatingSched, setCreatingSched] = useState(false)

  // Explain modal
  const [explainModal, setExplainModal] = useState(null) // { automationId, name }
  const [explanation, setExplanation] = useState('')
  const [explaining, setExplaining] = useState(false)

  // Import
  const importRef = React.useRef(null)
  const fetchSequence = React.useRef(0)
  const [listError, setListError] = useState('')

  const fetchData = useCallback(async () => {
    const sequence = ++fetchSequence.current
    try {
      const [autoRes, runsRes, schedRes] = await Promise.all([
        api.getAutomations({operations:true}),
        api.getAutomationRuns({ limit: 20, compact: 1 }),
        api.getSchedules(),
      ])
      if (sequence !== fetchSequence.current) return
      setListError('')
      setAutomations(autoRes.automations || [])
      setRuns(runsRes.runs || [])
      setSchedules(schedRes.schedules || [])
    } catch (e) {
      if (sequence === fetchSequence.current) setListError(e.message || 'Could not refresh workflows.')
    } finally {
      if (sequence === fetchSequence.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchData()
    const refresh = () => { if (document.visibilityState === 'visible') fetchData() }
    const timer = setInterval(refresh, 30000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      ++fetchSequence.current
      clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [fetchData])

  const handleDelete = async (id) => {
    try {
      await api.deleteAutomation(id)
      setAutomations((prev) => prev.filter((a) => a.id !== id))
    } catch (e) {
      console.error('Failed to delete:', e)
    }
  }

  const openRunDialog = async (automation) => {
    setLibrary(false)
    setRunError('')
    setRequestId(newUuid())
    setRehearsal(null)
    setTestStep('')
    setRunDialog(automation)
    setDevices([])
    setSelectedDevice(hostOnly(automation) ? 'worker-check' : '')
    setSelfHeal(false)
    if (automation.phone_assignment) {
      setSelectedDevice(assignedPhone(automation))
      return
    }
    if (hostOnly(automation)) return
    try {
      const res = await api.getDevices()
      const available = eligibleDevices(res.devices, automation)
      setDevices(available)
      setSelectedDevice(available[0]?.device_id || '')
      if (!available.length && automation.template_source?.device) setRunError('Reconnect the bound phone to run this copy.')
    } catch {
      setDevices([])
    }
  }

  const handleRun = async () => {
    if (!selectedDevice || !runDialog) return
    setLaunching(true)
    try {
      const run = await api.runAutomation(runDialog.id, runDialog.phone_assignment || hostOnly(runDialog) ? undefined : selectedDevice, selfHeal, runDialog.fingerprint)
      setRunDialog(null)
      navigate(`/automations/runs/${run.id}`)
    } catch (e) {
      setRunError(e.message)
    } finally {
      setLaunching(false)
    }
  }

  const rehearse = async (commit = false) => {
    setLaunching(true)
    setRunError('')
    try {
      const data = {device_id: runDialog.phone_assignment || hostOnly(runDialog) ? undefined : selectedDevice || undefined}
      if (testStep !== '') data.step_index = Number(testStep)
      if (commit) Object.assign(data, {commit:true, fingerprint:rehearsal.fingerprint})
      const result = await api.rehearseAutomation(runDialog.id, data)
      if (commit) {
        setRunDialog(null)
        navigate(`/automations/runs/${result.id}`)
      } else setRehearsal(result)
    } catch (e) { setRunError(e.message); setRehearsal(null) }
    finally { setLaunching(false) }
  }

  const requestApproval = async () => {
    setLaunching(true)
    setRunError('')
    try {
      const request = await api.requestWorkflowApproval(runDialog.id, {request_id:requestId})
      setRunDialog(null)
      navigate('/automations/approvals/'+request.id)
    } catch (err) {setRunError(err.message)}
    finally {setLaunching(false)}
  }

  const openScheduleDialog = async (automation) => {
    setScheduleError('')
    setScheduleDialog(automation)
    setSchedDevice('')
    setSchedInterval(60)
    try {
      const res = await api.getDevices()
      const available = eligibleDevices(res.devices, automation)
      setSchedDevices(available)
      setSchedDevice(available[0]?.device_id || '')
    } catch {
      setSchedDevices([])
    }
  }

  const handleCreateSchedule = async () => {
    if (!schedDevice || !scheduleDialog) return
    setCreatingSched(true)
    try {
      await api.createSchedule({
        automation_id: scheduleDialog.id,
        device_id: schedDevice,
        interval_minutes: Number(schedInterval),
      })
      setScheduleDialog(null)
      fetchData()
    } catch (e) {
      setScheduleError(e.message)
    } finally {
      setCreatingSched(false)
    }
  }

  const handleToggleSchedule = async (sched) => {
    try {
      await api.updateSchedule(sched.id, { enabled: !sched.enabled })
      fetchData()
    } catch (e) {
      window.alert(e.message)
    }
  }

  const handleDeleteSchedule = async (id) => {
    try {
      await api.deleteSchedule(id)
      setSchedules((prev) => prev.filter((s) => s.id !== id))
    } catch (e) {
      console.error('Failed to delete schedule:', e)
    }
  }

  const handleImport = async (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    setImportError('')
    try {
      const text = await file.text()
      const data = JSON.parse(text)
      const automation = await api.importAutomation(data)
      navigate(`/automations/${automation.id}/${automation.graph ? 'graph' : 'edit'}`)
    } catch (err) {
      setImportError(err.message)
    }
    e.target.value = ''
  }

  const handleExplain = async (automation) => {
    setExplainModal({ automationId: automation.id, name: automation.name })
    setExplanation('')
    setExplaining(true)
    try {
      const result = await api.explainAutomation(automation.id)
      setExplanation(result.explanation || result.error || 'No explanation available.')
    } catch (e) {
      setExplanation(`Failed: ${e.message}`)
    } finally {
      setExplaining(false)
    }
  }

  const filtered = automations.filter(a => {
    const ops = a.operations
    const needsAttention = ops?.review || ops?.approval || ['failed','blocked'].includes(ops?.last_live?.status)
    return (!attentionOnly || needsAttention) && [a.name, ...(a.tags || [])].some(value=>value?.toLowerCase().includes(filter.toLowerCase()))
  })

  const statusBadge = (status) => {
    const map = {
      completed: 'bg-emerald-500/10 text-emerald-400',
      failed: 'bg-red-500/10 text-red-400',
      skipped: 'bg-zinc-500/10 text-zinc-400',
      blocked: 'bg-amber-500/10 text-amber-400',
      running: 'bg-blue-500/10 text-blue-400',
      queued: 'bg-amber-500/10 text-amber-400',
      cancelled: 'bg-zinc-500/10 text-zinc-400',
    }
    return (
      <span
        className={`text-[10px] font-bold uppercase px-2 py-0.5 rounded ${map[status] || map.cancelled}`}
      >
        {status}
      </span>
    )
  }

  return (
    <>
      {/* Header */}
      <header className="min-h-14 py-2 border-b border-main flex flex-wrap gap-2 items-center justify-between px-4 sm:px-8 bg-body shrink-0">
        <h2 className="text-sm font-bold uppercase tracking-widest text-zinc-400">
          Automations
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          {tasks && <PhoneTasks initialTab={tasks === 'packages' ? 'transfer' : undefined} onClose={() => setTasks(false)} onChange={fetchData}/>}
          <button onClick={() => navigate('/automations/shared-posts')}
            className="border border-border-alt text-strong hover:bg-hover text-xs font-semibold px-3 py-1.5 rounded">
            Shared posts
          </button>
          <button onClick={() => navigate('/automations/reviews')}
            className="border border-border-alt text-strong hover:bg-hover text-xs font-semibold px-3 py-1.5 rounded">
            Run reviews
          </button>
          <button onClick={() => setTasks(true)}
            className="border border-border-alt text-strong hover:bg-hover text-xs font-semibold px-3 py-1.5 rounded flex items-center gap-2">
            <ScanLine className="w-3.5 h-3.5" /> Phone tasks
          </button>
          <button onClick={() => setLibrary(true)}
            className="border border-border-alt text-strong hover:bg-hover text-xs font-semibold px-3 py-1.5 rounded flex items-center gap-2">
            <FileStack className="w-3.5 h-3.5" /> Templates
          </button>
          <input
            ref={importRef}
            type="file"
            accept=".json"
            className="hidden"
            onChange={handleImport}
          />
          <button
            onClick={() => importRef.current?.click()}
            className="border border-main text-zinc-400 hover:text-strong text-xs font-bold px-3 py-1.5 rounded transition-colors flex items-center gap-2"
          >
            <Upload className="w-3 h-3" /> Import
          </button>
          <button
            onClick={() => navigate('/automations/new')}
            className="bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-bold px-4 py-1.5 rounded transition-colors flex items-center gap-2"
          >
            <Plus className="w-3 h-3" /> New Automation
          </button>
        </div>
      </header>

      {library && <TemplateLibrary onClose={() => setLibrary(false)} onInstall={fetchData} onRun={openRunDialog}
        onBrowse={() => {setLibrary(false); setTasks('packages')}} />}
      <div className="flex-1 overflow-y-auto p-6 space-y-6">
        {importError && <p role="alert" className="text-err text-sm">{importError}</p>}
        {listError && <p role="alert" className="text-err text-sm">{listError} <button className="underline" onClick={fetchData}>Retry</button></p>}
        {/* Filter */}
        <input
          type="text"
          placeholder="Filter by name or tag..."
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className="w-full max-w-md bg-body border border-main px-3 py-1.5 text-xs rounded focus:outline-none"
        />
        <label className="ml-4 inline-flex gap-2 items-center text-xs">
          <input type="checkbox" checked={attentionOnly} onChange={event => setAttentionOnly(event.target.checked)} />
          Needs attention
        </label>

        {/* Automations table */}
        <div className="bg-card border border-main rounded overflow-hidden">
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-main text-[10px] text-zinc-500 uppercase">
                <th className="text-left px-4 py-3 font-bold">Workflow</th>
                <th className="text-left px-4 py-3 font-bold">Target</th>
                <th className="text-left px-4 py-3 font-bold">Runs</th>
                <th className="text-left px-4 py-3 font-bold">Next start</th>
                <th className="text-right px-4 py-3 font-bold">Actions</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-zinc-600">
                    Loading...
                  </td>
                </tr>
              ) : filtered.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-8 text-center text-zinc-600">
                    {automations.length === 0
                      ? 'No automations yet. Create one to get started.'
                      : 'No automations match your filter.'}
                  </td>
                </tr>
              ) : (
                filtered.map((a) => (
                  <tr
                    key={a.id}
                    className="border-b border-main hover:bg-zinc-900/20 transition-colors"
                  >
                    <td className="px-4 py-3">
                      <Link className="font-medium hover:underline" to={`/automations/${a.id}/${a.graph ? 'graph' : 'edit'}`}>{a.name}</Link>
                      <span className="block text-zinc-400">{[stepCount(a), ...(a.tags || [])].join(' · ')}</span>
                      {a.updated_at && <span className="block text-zinc-500">Edited {timeAgo(Number(a.updated_at))}</span>}
                    </td>
                    <td className="px-4 py-3">{assignedPhone(a) ? 'Assigned · ' + assignedPhone(a) : hostOnly(a) ? 'Host' : 'Choose at run'}</td>
                    <td className="px-4 py-3"><WorkflowReceipts operations={a.operations}/></td>
                    <td className="px-4 py-3">{a.operations?.next_start
                      ? <time dateTime={new Date(a.operations.next_start.at * 1000).toISOString()}>
                          {new Date(a.operations.next_start.at * 1000).toLocaleString(undefined, {dateStyle:'short',timeStyle:'short'})}
                          <span className="block text-zinc-400">{a.operations.next_start.kind}</span>
                        </time> : 'Unscheduled'}</td>
                    <td className="px-4 py-3 text-right">
                      <div className="flex justify-end gap-1">
                        <button
                          onClick={() => handleExplain(a)}
                          className="p-1.5 rounded hover:bg-zinc-800 text-amber-500 hover:text-amber-400 transition-colors"
                          title="Explain"
                        >
                          <Lightbulb className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => navigate(`/automations/${a.id}/edit`)}
                          className="p-1.5 rounded hover:bg-zinc-800 text-zinc-400 hover:text-strong transition-colors"
                          title="Edit"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => navigate(`/automations/${a.id}/graph`)}
                          className={`p-1.5 rounded hover:bg-zinc-800 transition-colors ${
                            a.graph ? 'text-accent hover:text-accent-hover' : 'text-zinc-400 hover:text-strong'
                          }`}
                          title={a.graph ? 'Edit graph' : 'Open as graph'}
                        >
                          <Workflow className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => openRunDialog(a)}
                          className="p-1.5 rounded hover:bg-zinc-800 text-emerald-500 hover:text-emerald-400 transition-colors"
                          title="Run"
                        >
                          <Play className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => openScheduleDialog(a)}
                          className="p-1.5 rounded hover:bg-zinc-800 text-zinc-400 hover:text-blue-400 transition-colors"
                          title="Schedule"
                        >
                          <Timer className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => handleDelete(a.id)}
                          className="p-1.5 rounded hover:bg-zinc-800 text-zinc-400 hover:text-red-400 transition-colors"
                          title="Delete"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* Recent runs */}
        <div>
          <h3 className="text-[10px] font-bold text-zinc-500 uppercase tracking-widest mb-3">
            Recent Runs
          </h3>
          <div className="bg-card border border-main rounded overflow-hidden">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b border-main text-[10px] text-zinc-500 uppercase">
                  <th className="text-left px-4 py-3 font-bold">Automation</th>
                  <th className="text-left px-4 py-3 font-bold">Device</th>
                  <th className="text-left px-4 py-3 font-bold">Status</th>
                  <th className="text-left px-4 py-3 font-bold">Duration</th>
                  <th className="text-right px-4 py-3 font-bold" />
                </tr>
              </thead>
              <tbody>
                {runs.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="px-4 py-6 text-center text-zinc-600">
                      No runs yet.
                    </td>
                  </tr>
                ) : (
                  runs.map((r) => (
                    <tr
                      key={r.id}
                      className="border-b border-main hover:bg-zinc-900/20 transition-colors cursor-pointer"
                      onClick={() => navigate(`/automations/runs/${r.id}`)}
                    >
                      <td className="px-4 py-3 font-medium">
                        {r.automation_name || r.automation_id}
                      </td>
                      <td className="px-4 py-3 mono text-zinc-400 text-[10px]">
                        {r.device_id}
                      </td>
                      <td className="px-4 py-3">{statusBadge(r.status)}</td>
                      <td className="px-4 py-3 mono text-zinc-500 text-[10px]">
                        {r.finished_at && r.started_at
                          ? `${((Number(r.finished_at) - Number(r.started_at)) * 1000).toFixed(0)}ms`
                          : r.status === 'running' || r.status === 'queued'
                            ? 'In progress'
                            : '--'}
                      </td>
                      <td className="px-4 py-3 text-right text-zinc-500">
                        {(r.status === 'running' || r.status === 'queued') && (
                          <Loader className="w-3 h-3 animate-spin inline" />
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
        {/* Schedules */}
        {schedules.length > 0 && (
          <div>
            <h3 className="text-[10px] font-bold text-zinc-500 uppercase tracking-widest mb-3">
              Schedules
            </h3>
            <div className="bg-card border border-main rounded overflow-hidden">
              <table className="w-full text-xs">
                <thead>
                  <tr className="border-b border-main text-[10px] text-zinc-500 uppercase">
                    <th className="text-left px-4 py-3 font-bold">Automation</th>
                    <th className="text-left px-4 py-3 font-bold">Device</th>
                    <th className="text-left px-4 py-3 font-bold">Interval</th>
                    <th className="text-left px-4 py-3 font-bold">Next Run</th>
                    <th className="text-left px-4 py-3 font-bold">Status</th>
                    <th className="text-right px-4 py-3 font-bold">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {schedules.map((s) => (
                    <tr key={s.id} className="border-b border-main hover:bg-zinc-900/20 transition-colors">
                      <td className="px-4 py-3 font-medium">{s.automation_name}</td>
                      <td className="px-4 py-3 mono text-zinc-400 text-[10px]">{s.device_id}</td>
                      <td className="px-4 py-3 mono text-zinc-400">{s.interval_minutes}m</td>
                      <td className="px-4 py-3 mono text-zinc-500 text-[10px]">
                        {s.next_run_at ? new Date(s.next_run_at * 1000).toLocaleTimeString() : '--'}
                      </td>
                      <td className="px-4 py-3">
                        <span className={`text-[10px] font-bold uppercase px-2 py-0.5 rounded ${
                          s.enabled
                            ? 'bg-emerald-500/10 text-emerald-400'
                            : 'bg-zinc-500/10 text-zinc-400'
                        }`}>
                          {s.enabled ? 'Active' : 'Paused'}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right">
                        <div className="flex justify-end gap-1">
                          <button
                            onClick={() => handleToggleSchedule(s)}
                            className="p-1.5 rounded hover:bg-zinc-800 text-zinc-400 hover:text-strong transition-colors"
                            title={s.enabled ? 'Pause' : 'Resume'}
                          >
                            {s.enabled ? <Pause className="w-3.5 h-3.5" /> : <Play className="w-3.5 h-3.5" />}
                          </button>
                          <button
                            onClick={() => handleDeleteSchedule(s.id)}
                            className="p-1.5 rounded hover:bg-zinc-800 text-zinc-400 hover:text-red-400 transition-colors"
                            title="Delete schedule"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      {/* Run dialog overlay */}
      {runDialog && (
        <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50">
          <div className="bg-card border border-main rounded-lg w-full max-w-sm p-6">
            <div className="flex justify-between items-center mb-4">
              <h3 className="text-sm font-bold">{rehearsal ? 'Review rehearsal' : 'Run Automation'}</h3>
              <button
                onClick={() => setRunDialog(null)}
                className="text-zinc-500 hover:text-strong transition-colors"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-xs text-zinc-400 mb-4">
              <span className="text-strong font-medium">{runDialog.name}</span>{' '}
              &mdash; {stepCount(runDialog)}
            </p>
            {runError && <p role="alert" className="text-err text-sm mb-3">{runError}</p>}
            {!rehearsal && <label className="block mb-3 text-xs">Run scope
              <select value={testStep} onChange={e => {setTestStep(e.target.value); setRunError('')}}
                className="mt-1 w-full bg-body border border-main px-3 py-2 rounded">
                <option value="">Whole workflow</option>
                {(runDialog.graph?.nodes || runDialog.steps || []).map((step, index) =>
                  (!runDialog.graph || step.type.startsWith('dk.')) &&
                  <option key={index} value={index}>Test step {index + 1} · {step.label || step.type}</option>)}
              </select>
            </label>}
            {rehearsal ? <div className="mb-4 space-y-2 text-sm">
              {rehearsal.selection && <p>Test step {rehearsal.selection.index + 1} · {rehearsal.selection.label}</p>}
              <p>{rehearsal.device ? 'Phone · ' + rehearsal.device : 'Runs on this PC'}</p>
              <ul className="list-disc pl-5">{Object.entries(rehearsal.handlers).map(([kind, handler]) =>
                <li key={kind}>{handler.description}</li>)}</ul>
              {rehearsal.blockers.map(reason => <p key={reason} className="text-warn">{reason}</p>)}
            </div> : hostOnly(runDialog) ? <p className="text-sm mb-4">Runs on this PC without a phone.</p> : <>
            {(runDialog.graph?.nodes || runDialog.steps)?.some(s => ['dk.whatsapp_post_channel', 'whatsapp_post_channel'].includes(s.type)) && (
              <p className="text-xs text-warn mb-4">Check each channel step’s dry-run setting. Save any draft first and use an idle phone outside the daily send window. The daily schedule has its own dry-run switch.</p>
            )}
            <label className="block text-[10px] font-bold text-zinc-500 uppercase mb-1">
              Target Device
            </label>
            {runDialog.phone_assignment ? <p className="text-xs mb-4">Assigned phone · {assignedPhone(runDialog)}</p> : devices.length === 0 ? (
              <p className="text-xs text-zinc-500 mb-4">No devices connected.</p>
            ) : (
              <select
                value={selectedDevice}
                onChange={(e) => setSelectedDevice(e.target.value)}
                className="w-full bg-body border border-main px-3 py-2 text-xs rounded mb-4 focus:outline-none"
              >
                {devices.map((d) => (
                  <option key={d.device_id} value={d.device_id}>
                    {d.name || d.device_id} ({d.device_id})
                  </option>
                ))}
              </select>
            )}

            {/* Self-heal toggle */}
            {testStep === '' && !runDialog.graph && runDialog.steps?.some(s =>
              ['tap_by_text','tap_by_resource_id','assert_element','wait_for_element'].includes(s.type)) && <label className="flex items-center gap-2 mb-4 cursor-pointer group">
              <input
                type="checkbox"
                checked={selfHeal}
                onChange={(e) => setSelfHeal(e.target.checked)}
                className="rounded border-zinc-600 bg-body text-amber-500 focus:ring-amber-500 focus:ring-offset-0"
              />
              <span className="text-xs text-zinc-400 group-hover:text-zinc-300 transition-colors flex items-center gap-1.5">
                <HeartPulse className="w-3 h-3 text-amber-500" />
                Suggest selector repairs
              </span>
              <span className="text-[10px] text-zinc-600" title="Review changes in Run Detail. If local matching fails, the configured model may receive Android resource IDs.">
                (?)
              </span>
            </label>}

            </>}
            <div className="flex flex-wrap justify-end gap-2">
              <button
                onClick={() => rehearsal ? setRehearsal(null) : setRunDialog(null)}
                className="px-4 py-1.5 text-xs rounded border border-main text-zinc-400 hover:text-strong transition-colors"
              >
                {rehearsal ? 'Back' : 'Cancel'}
              </button>
              <button onClick={() => rehearse(!!rehearsal)} disabled={launching || !!rehearsal?.blockers.length}
                className="rounded border border-main px-3 py-1.5 text-xs disabled:opacity-50">
                {rehearsal ? 'Start rehearsal' : 'Preview rehearsal'}
              </button>
              {!rehearsal && testStep === '' && (runDialog.phone_assignment || hostOnly(runDialog)) && <button
                onClick={requestApproval} disabled={launching || selfHeal}
                className="rounded border border-main px-3 py-1.5 text-xs disabled:opacity-50">
                Request approval
              </button>}
              {!rehearsal && testStep === '' && (
              <button
                onClick={handleRun}
                disabled={!selectedDevice || launching}
                className="bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white text-xs font-bold px-4 py-1.5 rounded transition-colors flex items-center gap-2"
              >
                {launching ? (
                  <Loader className="w-3 h-3 animate-spin" />
                ) : (
                  <Play className="w-3 h-3 fill-current" />
                )}
                Run live
              </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Schedule dialog overlay */}
      {scheduleDialog && (
        <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50">
          <div className="bg-card border border-main rounded-lg w-full max-w-sm p-6">
            <div className="flex justify-between items-center mb-4">
              <h3 className="text-sm font-bold">Schedule Automation</h3>
              <button
                onClick={() => setScheduleDialog(null)}
                className="text-zinc-500 hover:text-strong transition-colors"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-xs text-zinc-400 mb-4">
              <span className="text-white font-medium">{scheduleDialog.name}</span>
              <span className="block mt-2">Enabling this interval activates the saved version. Review later edits in Phone tasks.</span>
              {scheduleError && <span role="alert" className="block text-amber-500">{scheduleError}</span>}
            </p>
            <label className="block text-[10px] font-bold text-zinc-500 uppercase mb-1">
              Target Device
            </label>
            {schedDevices.length === 0 ? (
              <p className="text-xs text-zinc-500 mb-4">No devices connected.</p>
            ) : (
              <select
                value={schedDevice}
                onChange={(e) => setSchedDevice(e.target.value)}
                className="w-full bg-body border border-main px-3 py-2 text-xs rounded mb-4 focus:outline-none"
              >
                {schedDevices.map((d) => (
                  <option key={d.device_id} value={d.device_id}>
                    {d.name || d.device_id} ({d.device_id})
                  </option>
                ))}
              </select>
            )}
            <label className="block text-[10px] font-bold text-zinc-500 uppercase mb-1">
              Interval (minutes)
            </label>
            <input
              type="number"
              min={1}
              value={schedInterval}
              onChange={(e) => setSchedInterval(e.target.value)}
              className="w-full bg-body border border-main px-3 py-2 text-xs rounded mb-4 focus:outline-none"
            />
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setScheduleDialog(null)}
                className="px-4 py-1.5 text-xs rounded border border-main text-zinc-400 hover:text-strong transition-colors"
              >
                Cancel
              </button>
              <button
                onClick={handleCreateSchedule}
                disabled={!schedDevice || creatingSched}
                className="bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white text-xs font-bold px-4 py-1.5 rounded transition-colors flex items-center gap-2"
              >
                {creatingSched ? (
                  <Loader className="w-3 h-3 animate-spin" />
                ) : (
                  <Timer className="w-3 h-3" />
                )}
                Create Schedule
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Explain modal */}
      {explainModal && (
        <div className="fixed inset-0 bg-black/70 flex items-center justify-center z-50">
          <div className="bg-card border border-main rounded-lg w-full max-w-lg p-6">
            <div className="flex justify-between items-center mb-4">
              <h3 className="text-sm font-bold flex items-center gap-2">
                <Lightbulb className="w-4 h-4 text-amber-400" />
                Explain: {explainModal.name}
              </h3>
              <button
                onClick={() => setExplainModal(null)}
                className="text-zinc-500 hover:text-strong transition-colors"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            {explaining ? (
              <div className="flex items-center gap-2 py-8 justify-center text-zinc-500 text-xs">
                <Loader className="w-4 h-4 animate-spin" /> Generating explanation...
              </div>
            ) : (
              <div className="text-xs text-zinc-300 whitespace-pre-wrap leading-relaxed max-h-[60vh] overflow-y-auto">
                {explanation}
              </div>
            )}
            <div className="flex justify-end mt-4">
              <button
                onClick={() => setExplainModal(null)}
                className="px-4 py-1.5 text-xs rounded border border-main text-zinc-400 hover:text-strong transition-colors"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}

function timeAgo(ts) {
  if (!ts) return ''
  const diff = Math.floor(Date.now() / 1000 - ts)
  if (diff < 60) return `${diff}s ago`
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`
  return `${Math.floor(diff / 86400)}d ago`
}
