// Preview theme edits immediately. Persist only after the server accepts the draft.
import React, { useLayoutEffect, useRef, useState } from 'react'
import { Check, Moon, Sun, Monitor, Upload, RotateCcw } from 'lucide-react'
import { Pane, Field, SaveBar } from './fields'
import { usePaneForm } from './usePaneForm'
import {
  ACCENT_PRESETS, DEFAULT_ACCENT, normalizeHex, setAccent, THEME_MODES,
  setThemeMode, applyAccent, applyThemeMode, getStoredAccent, getStoredThemeMode,
} from '../../theme'
import { setBrand, DEFAULT_BRAND_NAME } from '../../brand'
import { useAuth } from '../../auth/AuthContext'
import Logo from '../Logo'

const KEYS = ['appearance.theme', 'appearance.accent', 'appearance.brand_name', 'appearance.logo']

// A logo is stored inline as a data-URI. Downscale to <=256px and re-encode to PNG before
// saving so the settings row stays small (the backend also hard-caps the string length).
const LOGO_MAX_DIM = 256
function fileToLogoDataUri(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('Could not read the file'))
    reader.onload = () => {
      const img = new Image()
      img.onerror = () => reject(new Error('That file is not a valid image'))
      img.onload = () => {
        const scale = Math.min(1, LOGO_MAX_DIM / Math.max(img.width, img.height))
        const w = Math.round(img.width * scale)
        const h = Math.round(img.height * scale)
        const canvas = document.createElement('canvas')
        canvas.width = w
        canvas.height = h
        canvas.getContext('2d').drawImage(img, 0, 0, w, h)
        resolve(canvas.toDataURL('image/png'))
      }
      img.src = reader.result
    }
    reader.readAsDataURL(file)
  })
}

// Mini-preview palettes for the mode picker — literal hexes (not tokens) so each swatch
// shows its own look regardless of the currently-active theme. Mirror index.css.
const MODE_META = {
  dark: { label: 'Dark', icon: Moon, body: '#000000', side: '#0a0a0a', card: '#0a0a0a', border: '#1a1a1a' },
  light: { label: 'Light', icon: Sun, body: '#f6f7fb', side: '#f1f3f9', card: '#ffffff', border: '#e2e6ef' },
}

function ModePreview({ mode }) {
  // System shows a diagonal light/dark split; dark/light show their own palette.
  const isSystem = mode === 'system'
  const d = MODE_META.dark
  const l = MODE_META.light
  const p = isSystem ? d : MODE_META[mode]
  return (
    <div
      className="relative h-14 w-full rounded-md overflow-hidden border flex"
      style={{ borderColor: p.border, background: p.body }}
    >
      {isSystem && (
        <div
          className="absolute inset-0"
          style={{ background: `linear-gradient(135deg, ${d.body} 0 50%, ${l.body} 50% 100%)` }}
        />
      )}
      <div className="relative w-1/4 h-full" style={{ background: isSystem ? d.side : p.side }} />
      <div className="relative flex-1 p-1.5 flex flex-col gap-1">
        <div className="h-2 rounded-sm" style={{ background: isSystem ? l.card : p.card, border: `1px solid ${isSystem ? l.border : p.border}` }} />
        <div className="h-2 w-2/3 rounded-sm" style={{ background: isSystem ? l.card : p.card, border: `1px solid ${isSystem ? l.border : p.border}` }} />
      </div>
    </div>
  )
}

export default function Appearance({ settings, save, register }) {
  const reg = register || (() => ({}))
  const { isAdmin } = useAuth()
  const fileRef = useRef(null)
  const [logoError, setLogoError] = useState(null)
  const [reading, setReading] = useState(false)
  const f = usePaneForm(settings, KEYS, save)
  const mode = f.draft['appearance.theme'] || 'dark'
  const hexInput = f.draft['appearance.accent'] ?? DEFAULT_ACCENT
  const accent = normalizeHex(hexInput) || DEFAULT_ACCENT
  const nameDraft = f.draft['appearance.brand_name'] || ''
  const logo = f.draft['appearance.logo'] || ''
  const choose = value => f.set('appearance.accent', value)

  useLayoutEffect(() => {
    setThemeMode(settings['appearance.theme'])
    setAccent(settings['appearance.accent'])
    setBrand({ brandName: settings['appearance.brand_name'] || '', logo: settings['appearance.logo'] || '' })
  }, [settings])

  useLayoutEffect(() => {
    applyThemeMode(mode)
    applyAccent(accent)
    return () => {
      applyThemeMode(getStoredThemeMode())
      applyAccent(getStoredAccent())
    }
  }, [mode, accent, settings])

  const onLogoPick = async e => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setLogoError(null)
    setReading(true)
    try {
      const uri = await fileToLogoDataUri(file)
      if (uri.length > 512 * 1024) throw new Error('Choose a smaller image.')
      f.set('appearance.logo', uri)
    } catch (err) {
      setLogoError(err.message)
    } finally {
      setReading(false)
    }
  }

  return (
    <Pane title="Appearance" description="Preview a theme and accent, then save your changes for this instance.">
      <div className="settings-group">
        <Field
          label="Theme"
          help="System follows the light or dark mode on each device."
          register={reg('theme-mode')}
        >
          <div className="grid grid-cols-3 gap-1.5 w-full">
            {THEME_MODES.map((m) => {
              const meta = m === 'system'
                ? { label: 'System', icon: Monitor }
                : MODE_META[m]
              const Icon = meta.icon
              const active = mode === m
              return (
                <button
                  key={m}
                  type="button"
                  aria-pressed={active}
                  onClick={() => f.set('appearance.theme', m)}
                  className={`rounded-lg border p-2 text-left transition-colors ${
                    active ? 'border-accent bg-accent/5' : 'border-main hover:border-alt'
                  }`}
                >
                  <ModePreview mode={m} />
                  <div className="flex items-center gap-1 mt-2">
                    <Icon className={`w-3.5 h-3.5 ${active ? 'text-accent' : 'text-zinc-400'}`} />
                    <span className={`text-xs font-medium ${active ? 'text-strong' : 'text-zinc-400'}`}>
                      {meta.label}
                    </span>
                    {active && <Check className="w-3.5 h-3.5 text-accent ml-auto" />}
                  </div>
                </button>
              )
            })}
          </div>
        </Field>

        <Field
          label="Accent color"
          help="Recolors buttons, links, active states, and charts."
          register={reg('accent-color')}
        >
          <div className="flex items-center gap-2">
            {/* Native color picker — click the swatch to open the OS eyedropper/wheel. */}
            <input
              type="color"
              value={accent}
              onChange={(e) => choose(e.target.value)}
              title="Pick a custom color"
              className="w-8 h-8 rounded-md border border-alt shrink-0 bg-transparent cursor-pointer p-0"
              style={{ backgroundColor: accent }}
            />
            <input
              type="text"
              value={hexInput}
              aria-label="Accent hex color"
              pattern="#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})"
              required
              onChange={e => choose(e.target.value)}
              className="w-28 bg-body border border-alt rounded-md px-3 py-2 text-sm text-zinc-200 font-mono focus:outline-none focus:border-accent"
            />
          </div>
        </Field>

        {/* Presets */}
        <div className="flex flex-wrap justify-end gap-2 px-5 pb-5">
          {ACCENT_PRESETS.map((p) => {
            const active = normalizeHex(p.hex) === accent
            return (
              <button
                key={p.hex}
                type="button"
                onClick={() => choose(p.hex)}
                title={p.name}
                aria-pressed={active}
                className={`w-9 h-9 rounded-md flex items-center justify-center border transition-transform hover:scale-105 ${
                  active ? 'border-strong' : 'border-transparent'
                }`}
                style={{ backgroundColor: p.hex }}
              >
                {active && <Check className="w-4 h-4 text-white drop-shadow" />}
              </button>
            )
          })}
          <button
            type="button"
            onClick={() => choose(DEFAULT_ACCENT)}
            className="h-9 px-3 rounded-md border border-alt text-xs text-zinc-400 hover:text-strong"
          >
            Reset
          </button>
        </div>

      </div>

      {isAdmin && (
        <div className="settings-group">
          <Field label="Branding" help="Shown in the sidebar, on the login screen and in the browser tab."
            htmlFor="brand-name" register={reg('white-label')}>
            <div className="space-y-4 w-full">
              <div className="flex gap-2 items-center">
                {logo ? <img className="w-9 h-9 object-contain" src={logo} alt="Logo preview" /> :
                  <Logo size={36} className="shrink-0" useDefault />}
                <input id="brand-name" aria-label="Brand name" value={nameDraft}
                  onChange={e => f.set('appearance.brand_name', e.target.value)}
                  placeholder={DEFAULT_BRAND_NAME}
                  className="flex-1 bg-body border border-alt rounded-md px-3 py-2 text-sm" />
              </div>
              <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/svg+xml,image/webp"
                className="hidden" onChange={onLogoPick} />
              <div className="flex gap-2 flex-wrap">
                <button className="settings-button" disabled={reading} onClick={() => fileRef.current?.click()}>
                  <Upload size={15} />{reading ? 'Reading…' : 'Upload logo'}
                </button>
                {logo && <button className="settings-button" disabled={reading}
                  onClick={() => f.set('appearance.logo', '')}>Remove</button>}
              </div>
              <p className="text-xs text-secondary">PNG, JPG, SVG or WebP. Resized to fit 256 × 256 px.</p>
              {logoError && <p role="alert" className="text-xs text-err">{logoError}</p>}
              <button className="flex items-center gap-2 text-xs text-secondary" disabled={reading}
                onClick={() => { f.set('appearance.brand_name', ''); f.set('appearance.logo', ''); setLogoError(null) }}>
                <RotateCcw size={14} /> Restore DeviceKit branding
              </button>
            </div>
          </Field>
        </div>
      )}
      <SaveBar error={f.error} dirty={f.dirty} saving={f.saving || reading} savedAt={f.savedAt}
        onSave={f.persist} onReset={() => { f.reset(); setLogoError(null) }} />
    </Pane>
  )
}
