// AI settings pane (plan 12 + plan 19): Prompture model configuration, backend selection
// (direct provider keys vs a prompture-hub gateway), provider/hub secrets.
//
// The default model + per-feature overrides go through the shared pane-form (persisted as
// `ai.default_model` / `ai.model_overrides`, plus `ai.backend` / `ai.hub.url`). Secrets are
// handled separately: the backend redacts them on read (booleans), and blank clears — so
// this pane only sends secrets the user actually typed.
//
// On the hub backend the pane probes `GET /ai/hub/health` (a server-side proxy — the hub
// URL never needs to be browser-reachable) and, when the hub answers, feeds its key-scoped
// `/v1/models` list into the model pickers so users choose from what their key allows.
import React, { useCallback, useEffect, useState } from 'react'
import { Sparkles, RefreshCw, ExternalLink } from 'lucide-react'
import { Pane, Field, TextInput, Select, SaveBar } from './fields'
import { usePaneForm } from './usePaneForm'
import { api } from '../../api'

const KEYS = ['ai.default_model', 'ai.model_overrides', 'ai.backend', 'ai.hub.url']

// Model id used across every AI feature unless overridden below.
const FEATURES = [
  { key: 'generation', label: 'Automation generation', help: 'Turn instructions into automation steps.' },
  { key: 'self_heal', label: 'Self-heal', help: 'Repairing a failed step mid-run.' },
  { key: 'analysis', label: 'Failure analysis', help: 'Explaining debug bundles.' },
]

// Known providers → the env var Prompture reads. Presence shown from the redacted booleans.
const PROVIDERS = [
  { name: 'Anthropic', env: 'ANTHROPIC_API_KEY' },
  { name: 'OpenAI', env: 'OPENAI_API_KEY' },
  { name: 'Google (Gemini)', env: 'GEMINI_API_KEY' },
]

// Free-text model input that upgrades to a picker when the hub reports what this key may use.
function ModelInput({ id, value, onChange, placeholder, hubModels }) {
  if (hubModels && hubModels.length > 0) {
    return (
      <Select
        id={id}
        value={value ?? ''}
        onChange={(v) => onChange(v || null)}
        options={[{ value: '', label: placeholder }, ...hubModels.map((m) => ({ value: m, label: m }))]}
      />
    )
  }
  return <TextInput id={id} value={value} onChange={(v) => onChange(v || null)} placeholder={placeholder} />
}

// Undefined keeps the stored key. Only an explicit Remove queues a clear.
function SecretInput({ label, id, present, value, onChange, disabled }) {
  const [editing, setEditing] = useState(false)
  const removing = value === ''
  const cancel = () => { onChange(undefined); setEditing(false) }
  return (
    <Field label={label} htmlFor={id} help={removing ? 'Will be removed on save' : present ? 'Key configured' : 'No key configured'}>
      <div className="flex gap-2 items-center w-full justify-end">
        {editing && !removing && (
          <input id={id} type="password" autoComplete="new-password" value={value || ''}
            placeholder="Paste key" aria-label={label} disabled={disabled}
            onChange={e => onChange(e.target.value.trim() || undefined)}
            className="flex-1 min-w-0 bg-body border border-alt rounded-md px-3 py-2 text-sm" />
        )}
        {editing || removing ? (
          <button className="settings-button" disabled={disabled} onClick={cancel}>{removing ? 'Undo' : 'Cancel'}</button>
        ) : (
          <>
            {present && <button className="settings-button text-err" disabled={disabled} onClick={() => onChange('')}>Remove</button>}
            <button className="settings-button" disabled={disabled} onClick={() => setEditing(true)}>{present ? 'Change' : 'Set key'}</button>
          </>
        )}
      </div>
    </Field>
  )
}

// Health probe + setup help for the hub backend (phase-10 Test-Connection pattern).
function HubStatus({ health, probing, onProbe }) {
  const url = health?.url || 'http://localhost:1984'
  return (
    <div className="rounded-md border border-alt bg-card p-3 space-y-2">
      <div className="flex items-center gap-2">
        {probing ? (
          <span className="w-2 h-2 rounded-full bg-zinc-500 animate-pulse" />
        ) : (
          <span className={`w-2 h-2 rounded-full ${health?.reachable ? 'bg-emerald-400' : 'bg-red-400'}`} />
        )}
        <span className="text-sm text-zinc-200">
          {probing
            ? 'Probing hub…'
            : health?.reachable
              ? `Hub reachable${health.models?.length ? ` · ${health.models.length} model${health.models.length === 1 ? '' : 's'} allowed` : ''}`
              : `Hub not reachable at ${url}`}
        </span>
        <button
          type="button"
          onClick={onProbe}
          disabled={probing}
          className="ml-auto text-xs text-zinc-400 hover:text-strong flex items-center gap-1 disabled:opacity-40"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${probing ? 'animate-spin' : ''}`} />
          Test
        </button>
      </div>
      {health?.reachable && health?.models_error && (
        <p className="text-xs text-amber-400">{health.models_error}</p>
      )}
      {health?.reachable && (
        <a
          href={`${url}/app/`}
          target="_blank"
          rel="noreferrer"
          className="text-xs text-blue-400 hover:text-blue-300 inline-flex items-center gap-1"
        >
          Open hub dashboard <ExternalLink className="w-3 h-3" />
        </a>
      )}
      {!probing && health && !health.reachable && (
        <div className="text-xs text-zinc-500 space-y-1 pt-1">
          <p>
            Install and start the hub:{' '}
            <span className="font-mono text-zinc-300">pip install prompture-hub</span> then{' '}
            <span className="font-mono text-zinc-300">prompture-hub</span>. Run it natively (not in
            Docker) so it can reach localhost model servers like Ollama.
          </p>
          <p>
            Then open <span className="font-mono text-zinc-300">{url}/app/</span>, create an API key
            (<span className="font-mono">ph_…</span>), and paste it below.
          </p>
        </div>
      )}
    </div>
  )
}

export default function AiSettings({ settings, save, register }) {
  const reg = register || (() => ({}))
  const [secrets, setSecrets] = useState({})
  const [resetId, setResetId] = useState(0)
  const hasSecretEdits = Object.keys(secrets).length > 0
  const setSecret = (name, value) => setSecrets(previous => {
    const next = { ...previous }
    if (value === undefined) delete next[name]
    else next[name] = value
    return next
  })
  const resetSecrets = () => { setSecrets({}); setResetId(n => n + 1) }
  const f = usePaneForm(settings, KEYS, async patch => {
    if ('ai.hub.key' in secrets) patch['ai.hub.key'] = secrets['ai.hub.key']
    else if (hasSecretEdits) patch['ai.provider_keys'] = secrets
    await save(patch)
    resetSecrets()
  })
  const overrides = f.draft['ai.model_overrides'] || {}
  const setOverride = (feature, value) =>
    f.set('ai.model_overrides', { ...overrides, [feature]: value })

  const backend = f.draft['ai.backend'] || 'direct'
  const hubKeySet = !!settings?.['ai.hub.key']

  const [health, setHealth] = useState(null)
  const [probing, setProbing] = useState(false)

  const probe = useCallback(async () => {
    setProbing(true)
    try {
      setHealth(await api.getAiHubHealth())
    } catch {
      setHealth({ reachable: false })
    } finally {
      setProbing(false)
    }
  }, [])

  // The health endpoint tests the saved configuration, never the draft.
  const canProbe = backend === 'hub' && settings['ai.backend'] === 'hub' &&
    f.draft['ai.hub.url'] === settings['ai.hub.url'] && !hasSecretEdits
  useEffect(() => {
    if (canProbe) probe()
  }, [canProbe, settings, probe])

  const hubModels = canProbe ? health?.models : null

  return (
    <Pane
      title="AI models"
      description="Choose a provider and set the models used for automation and troubleshooting."
    >
      <Field
        label="Backend"
        help="Connect directly with provider keys or route requests through Prompture Hub."
        htmlFor="ai-backend"
        register={reg('ai-backend')}
      >
        <Select
          id="ai-backend"
          disabled={hasSecretEdits || f.saving}
          value={backend}
          onChange={(v) => f.set('ai.backend', v)}
          options={[
            { value: 'direct', label: 'Direct (provider keys)' },
            { value: 'hub', label: 'Prompture Hub' },
          ]}
        />
      </Field>

      {hasSecretEdits && <p className="text-secondary text-sm">Save or discard key changes before switching backends.</p>}
      {backend === 'hub' && (
        <>
          <Field
            label="Hub URL"
            help="Where prompture-hub is running. The backend probes it server-side."
            htmlFor="ai-hub-url"
            register={reg('ai-hub-url')}
          >
            <TextInput
              id="ai-hub-url"
              value={f.draft['ai.hub.url']}
              onChange={(v) => f.set('ai.hub.url', v || null)}
              placeholder="http://localhost:1984"
            />
          </Field>
          {canProbe ? <HubStatus health={health} probing={probing} onProbe={probe} /> :
            <p className="text-secondary text-sm">Save to check the hub connection and load models.</p>}
          <SecretInput key={resetId} label="Hub key" id="hub-key" present={hubKeySet}
            value={secrets['ai.hub.key']} onChange={value => setSecret('ai.hub.key', value)} disabled={f.saving} />
        </>
      )}

      <Field
        label="Default model"
        help={
          hubModels?.length
            ? 'Models your hub key is allowed to use.'
            : "e.g. claude/claude-sonnet-4-20250514. Blank uses the server's PROMPTURE_DEFAULT_MODEL."
        }
        htmlFor="ai-default-model"
        register={reg('ai-default-model')}
      >
        <ModelInput
          id="ai-default-model"
          value={f.draft['ai.default_model']}
          onChange={(v) => f.set('ai.default_model', v)}
          placeholder="claude/claude-sonnet-4-20250514"
          hubModels={hubModels}
        />
      </Field>

      <div className="pt-2" {...reg('ai-model-overrides')}>
        <div className="flex items-center gap-2 mb-3">
          <Sparkles className="w-4 h-4 text-accent" />
          <h3 className="text-sm font-semibold text-zinc-200">Per-feature overrides</h3>
        </div>
        <div className="space-y-4">
          {FEATURES.map((feat) => (
            <Field key={feat.key} label={feat.label} help={feat.help} htmlFor={`ov-${feat.key}`}>
              <ModelInput
                id={`ov-${feat.key}`}
                value={overrides[feat.key]}
                onChange={(v) => setOverride(feat.key, v || undefined)}
                placeholder="use default"
                hubModels={hubModels}
              />
            </Field>
          ))}
        </div>
      </div>

      {backend === 'direct' && (
        <section {...reg('ai-provider-keys')}>
          <h3 className="font-semibold text-strong">Provider keys</h3>
          <p className="text-secondary text-[13px] mt-1 mb-3">Keys are stored on the server. Saved keys stay hidden.</p>
          <div className="settings-group" key={resetId}>
            {PROVIDERS.map(({name, env}) => (
              <SecretInput key={env} id={env} label={name} present={!!settings['ai.provider_keys']?.[env]}
                value={secrets[env]} onChange={value => setSecret(env, value)} disabled={f.saving} />
            ))}
          </div>
        </section>
      )}
      <SaveBar error={f.error} dirty={f.dirty || hasSecretEdits} saving={f.saving} savedAt={f.savedAt}
        onSave={f.persist} onReset={() => { f.reset(); resetSecrets() }} />
    </Pane>
  )
}
