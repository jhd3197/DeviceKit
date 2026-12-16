import React, { useEffect, useState } from 'react'
import { api } from '../api'

export default function WorkflowLimits({ workflowId }) {
  const [settings, setSettings] = useState(null)
  const [values, setValues] = useState({})
  const [message, setMessage] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    let active = true
    api.workflowLimits(workflowId).then(data => {
      if (active) { setSettings(data); setValues(data.limits) }
    }).catch(error => { if (active) setMessage(error.message) })
    return () => { active = false }
  }, [workflowId])

  async function save(event) {
    event.preventDefault()
    setSaving(true)
    try {
      const data = await api.workflowLimits(workflowId, {previous: settings.limits, limits: values})
      setSettings(data)
      setValues(data.limits)
      setMessage('Limits saved for future runs.')
    } catch (error) {
      setMessage(error.message)
      if (error.status === 409) {
        try {
          const data = await api.workflowLimits(workflowId)
          setSettings(data)
          setValues(data.limits)
        } catch (reloadError) { setMessage(reloadError.message) }
      }
    } finally { setSaving(false) }
  }

  return <form onSubmit={save} className="space-y-3">
    {settings && <>
      <p>Time starts when the run is queued. A device branch or a called workflow spends from the same limits.</p>
      <p>Local selector matching is free. A repair model call needs a positive token and spending allowance. DeviceKit reserves an estimate before each call and keeps it when usage is unavailable.</p>
      <div className="grid gap-3 sm:grid-cols-2">{Object.entries(settings.fields).map(([name, field]) =>
        <label key={name} className="grid gap-1">{field.label}
          <input type="number" required step="1" min={field.min} max={field.max} value={values[name]}
            className="rounded border border-border-alt bg-body p-2 text-sm"
            onChange={event => {
              const value = event.target.value
              setValues(old => ({...old, [name]: value === '' ? '' : Number(value)}))
              setMessage('')
            }}/>
        </label>)}</div>
      <button type="submit" disabled={saving} className="rounded border border-border-alt px-3 py-2 font-semibold">Save limits</button>
    </>}
    {message && <p role="status">{message}</p>}
  </form>
}
