import React, { useEffect, useRef } from 'react'
import { useBlocker } from 'react-router-dom'
import { Check, CircleDot } from 'lucide-react'

export function Pane({ title, description, children }) {
  const content = React.Children.toArray(children)
  const footer = content.find(child => child.type === SaveBar)
  return (
    <section className="settings-pane" aria-labelledby="settings-title">
      <div className="settings-scroll">
        <div className="settings-inner">
          <header className="mb-7">
            <h2 id="settings-title" className="text-2xl font-semibold tracking-tight text-strong">{title}</h2>
            {description && <p className="mt-1.5 text-sm text-secondary">{description}</p>}
          </header>
          <div className="space-y-6">{content.filter(child => child !== footer)}</div>
        </div>
      </div>
      {footer}
    </section>
  )
}

export function Field({ label, help, htmlFor, children, register }) {
  return (
    <div {...register} className="settings-field">
      <div>
        <label htmlFor={htmlFor} className="text-sm font-medium text-strong block">{label}</label>
        {help && <p className="text-[13px] leading-5 text-secondary mt-1 max-w-sm">{help}</p>}
      </div>
      <div className="settings-control">{children}</div>
    </div>
  )
}

export function TextInput({ id, value, onChange, placeholder, type = 'text', className = '' }) {
  return (
    <input
      id={id}
      type={type}
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      className={`w-full bg-body border border-alt rounded-md px-3 py-2 text-sm text-zinc-200 placeholder:text-zinc-600 focus:outline-none focus:border-accent ${className}`}
    />
  )
}

export function NumberInput({ id, value, onChange, min, max, step = 1, suffix }) {
  return (
    <div className="flex items-center gap-2">
      <input
        id={id}
        type="number" required
        value={value ?? ''}
        min={min}
        max={max}
        step={step}
        onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))}
        className="w-24 bg-body border border-alt rounded-md px-3 py-2 text-sm text-zinc-200 focus:outline-none focus:border-accent"
      />
      {suffix && <span className="text-xs text-zinc-500">{suffix}</span>}
    </div>
  )
}

export function Select({ id, value, onChange, options, disabled }) {
  return (
    <select
      disabled={disabled}
      id={id}
      value={value ?? ''}
      onChange={(e) => onChange(e.target.value)}
      className="w-full bg-body border border-alt rounded-md px-3 py-2 text-sm text-zinc-200 focus:outline-none focus:border-accent"
    >
      {options.map((o) => (
        <option key={o.value} value={o.value}>
          {o.label}
        </option>
      ))}
    </select>
  )
}

// An accessible on/off toggle.
export function Toggle({ id, checked, onChange }) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors ${
        checked ? 'bg-accent' : 'bg-zinc-700'
      }`}
    >
      <span
        className={`inline-block h-4 w-4 transform rounded-full bg-white transition-transform ${
          checked ? 'translate-x-6' : 'translate-x-1'
        }`}
      />
    </button>
  )
}

function LeaveDialog({ blocker, saving }) {
  const ref = useRef(null)
  useEffect(() => {
    const dialog = ref.current
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return (
    <dialog ref={ref} className="settings-dialog" aria-labelledby="leave-title"
      onCancel={e => { e.preventDefault(); blocker.reset() }}>
      <h3 id="leave-title" className="font-semibold text-base">{saving ? 'Saving changes…' : 'Discard unsaved changes?'}</h3>
      <p className="text-sm text-secondary mt-2">{saving ? 'Wait for the save to finish before leaving.' : 'Your edits in this section will be lost.'}</p>
      <div className="mt-6 flex gap-2 justify-end">
        <button className="settings-button" onClick={blocker.reset}>Stay</button>
        {!saving && <button className="settings-button text-err" onClick={blocker.proceed}>Discard and leave</button>}
      </div>
    </dialog>
  )
}

export function SaveBar({ dirty, saving, onSave, onReset, savedAt, error }) {
  const ref = useRef(null)
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    dirty && currentLocation.pathname !== nextLocation.pathname
  )
  useEffect(() => {
    if (!dirty) return
    const warn = e => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  useEffect(() => {
    if (blocker.state === 'blocked' && !dirty) blocker.proceed()
  }, [blocker, dirty])

  function submit() {
    const invalid = ref.current.closest('.settings-pane').querySelector('input:invalid')
    if (invalid) return invalid.reportValidity()
    onSave()
  }

  return (
    <footer ref={ref} className="settings-footer">
      <div className="settings-inner">
        {error && <p role="alert" className="text-err text-sm mb-2">{error}</p>}
        <div className="settings-actions">
          <span role="status" className="mr-auto flex items-center gap-2 text-[13px]">
            {dirty ? <CircleDot size={15} className="text-accent" /> : <Check size={16} className="text-ok" />}
            {saving ? 'Saving…' : dirty ? 'Unsaved changes' : savedAt ? 'Changes saved' : 'All changes saved'}
          </span>
          {dirty && <button type="button" className="settings-button" disabled={saving} onClick={onReset}>Discard</button>}
          <button type="button" className="settings-button primary" disabled={!dirty || saving} onClick={submit}>
            {saving ? 'Saving…' : 'Save changes'}
          </button>
        </div>
      </div>
      {blocker.state === 'blocked' && <LeaveDialog blocker={blocker} saving={saving} />}
    </footer>
  )
}
