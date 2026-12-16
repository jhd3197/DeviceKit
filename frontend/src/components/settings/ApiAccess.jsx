import React, { useState } from 'react'
import { Eye, EyeOff, Copy, Check, KeyRound } from 'lucide-react'
import { Pane, Field, SaveBar } from './fields'

const LS_KEY = 'devicekit_api_key'

export default function ApiAccess({ register, onKeySaved, loadError }) {
  const reg = register || (() => ({}))
  const [value, setValue] = useState(() => localStorage.getItem(LS_KEY) || '')
  const [baseline, setBaseline] = useState(value)
  const [show, setShow] = useState(false)
  const [copied, setCopied] = useState(false)
  const [savedAt, setSavedAt] = useState(null)

  const dirty = value !== baseline

  const save = () => {
    if (value) localStorage.setItem(LS_KEY, value)
    else localStorage.removeItem(LS_KEY)
    setBaseline(value)
    setSavedAt(Date.now())
    onKeySaved?.()
  }

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      /* clipboard unavailable */
    }
  }

  if (import.meta.env.VITE_API_KEY) {
    return (
      <Pane title="Browser API key" description="This build supplies the API key.">
        <p {...reg('api-key')}>Change VITE_API_KEY in the frontend build configuration to replace it.</p>
      </Pane>
    )
  }

  return (
    <Pane
      title="Browser API key"
      description="This browser sends the key with API requests to DeviceKit."
    >
      {loadError && <p role="alert" className="text-err">Could not load server settings. {loadError}</p>}
      <Field
        label="API key"
        help="Saved in this browser only. Leave blank to remove the stored key."
        htmlFor="api-key"
        register={reg('api-key')}
      >
        <div className="flex items-center gap-2 w-full">
          <div className="relative flex-1">
            <KeyRound className="w-4 h-4 text-zinc-600 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              id="api-key"
              type={show ? 'text' : 'password'}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder="No key stored"
              className="w-full bg-body border border-alt rounded-md pl-9 pr-3 py-2 text-sm text-zinc-200 font-mono placeholder:text-zinc-600 focus:outline-none focus:border-accent"
            />
          </div>
          <button
            type="button"
            onClick={() => setShow((s) => !s)}
            title={show ? 'Hide' : 'Show'}
            className="p-2 text-zinc-400 hover:text-strong border border-alt rounded-md"
          >
            {show ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
          </button>
          <button
            type="button"
            onClick={copy}
            disabled={!value}
            title="Copy"
            className="p-2 text-zinc-400 hover:text-strong border border-alt rounded-md disabled:opacity-40"
          >
            {copied ? <Check className="w-4 h-4 text-emerald-400" /> : <Copy className="w-4 h-4" />}
          </button>
        </div>
      </Field>

      <div className="rounded-md border border-main bg-card p-4 text-xs text-zinc-500 leading-relaxed">
        Use a server-issued key or the shared key configured by your administrator.
        Changes apply to new requests. Reload to reconnect existing streams.
      </div>

      <SaveBar dirty={dirty} saving={false} savedAt={savedAt} onSave={save} onReset={() => setValue(baseline)} />
    </Pane>
  )
}
