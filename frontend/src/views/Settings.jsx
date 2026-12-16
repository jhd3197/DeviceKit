import React, { useCallback, useEffect, useState, useRef } from 'react'
import { Link, useParams, useNavigate } from 'react-router-dom'
import {
  Settings as SettingsIcon,
  KeyRound,
  Info,
  ArrowLeft, Search, X, ChevronRight, RotateCw,
  Sparkles,
  MonitorPlay,
  Package,
  Bell,
  Palette,
  Puzzle,
  Users as UsersIcon,
  Lock,
  Building2,
  History,
  ShieldCheck,
} from 'lucide-react'

import { api } from '../api'
import { useAuth } from '../auth/AuthContext'
import { useSettingFocus } from '../hooks/useSettingFocus'
import { useContributions } from '../extensions/contributions'
import ExtensionSlot from '../extensions/ExtensionSlot'
import General from '../components/settings/General'
import ApiAccess from '../components/settings/ApiAccess'
import About from '../components/settings/About'
import AiSettings from '../components/settings/AiSettings'
import Streaming from '../components/settings/Streaming'
import Bundles from '../components/settings/Bundles'
import Appearance from '../components/settings/Appearance'
import NotificationsPane from '../components/settings/NotificationsPane'
import Users from '../components/settings/Users'
import ApiKeysPane from '../components/settings/ApiKeysPane'
import Workspaces from '../components/settings/Workspaces'
import Vault from '../components/settings/Vault'
import AuditLog from '../components/settings/AuditLog'
import Security from '../components/settings/Security'

import { Pane as SettingsPane } from '../components/settings/fields'
import { SETTINGS_INDEX } from '../data/settingsIndex'
import Logo from '../components/Logo'
import './Settings.css'

function ExtensionPanels({ settings, save }) {
  return (
    <SettingsPane title="Extensions" description="Preferences from installed extensions.">
      <ExtensionSlot name="settings.panels" settings={settings} save={save} className="space-y-6" />
    </SettingsPane>
  )
}

const GROUPS = [
  ['Instance', [
    ['general', 'General', SettingsIcon, General],
    ['appearance', 'Appearance', Palette, Appearance],
    ['notifications', 'Notifications', Bell, NotificationsPane],
    ['workspaces', 'Workspaces', Building2, Workspaces],
  ]],
  ['Devices & automation', [
    ['streaming', 'Streaming', MonitorPlay, Streaming],
    ['ai', 'AI models', Sparkles, AiSettings],
    ['bundles', 'Debug bundles', Package, Bundles],
    ['extensions', 'Extensions', Puzzle, ExtensionPanels],
  ]],
  ['Access & security', [
    ['account', 'Account & 2FA', ShieldCheck, Security],
    ['api', 'Browser API key', KeyRound, ApiAccess],
    ['users', 'Users', UsersIcon, Users, true],
    ['apikeys', 'Server API keys', KeyRound, ApiKeysPane, true],
    ['vault', 'Secrets vault', Lock, Vault, true],
    ['audit', 'Audit log', History, AuditLog, true],
  ]],
  ['Support', [['about', 'About', Info, About]]],
]

function SettingsSearch({ tabs, isAdmin, settings }) {
  const [query, setQuery] = useState('')
  const input = useRef(null)
  const navigate = useNavigate()
  const words = query.trim().toLowerCase().split(/\s+/)
  const results = SETTINGS_INDEX.flatMap(entry => {
    const tab = tabs.find(([id]) => id === entry.tab)
    if (!tab || (entry.adminOnly && !isAdmin)) return []
    const text = [entry.label, entry.keywords, tab[1], entry.description].join(' ').toLowerCase()
    if (!words.every(w => text.includes(w))) return []
    const hub = settings?.['ai.backend'] === 'hub'
    const hidden = (entry.id === 'ai-hub-url' && !hub) || (entry.id === 'ai-provider-keys' && hub)
    const target = hidden ? 'ai-backend' : entry.id
    return [{ ...entry, group: tab[1], to: `/settings/${entry.tab}?focus=setting:${target}` }]
  })

  useEffect(() => {
    function shortcut(event) {
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey ||
          event.target.closest('input, textarea, select, [contenteditable], dialog')) return
      event.preventDefault()
      input.current.focus()
    }
    document.addEventListener('keydown', shortcut)
    return () => document.removeEventListener('keydown', shortcut)
  }, [])

  return (
    <div className="settings-search" onBlur={e => {
      if (!e.currentTarget.contains(e.relatedTarget)) setQuery('')
    }} onKeyDown={e => {
      if (e.key === 'Escape') { setQuery(''); input.current.focus() }
      if (e.key === 'Enter' && e.target === input.current && results.length && query.trim()) {
        navigate(results[0].to)
        setQuery('')
      }
      if (['ArrowDown', 'ArrowUp'].includes(e.key)) {
        e.preventDefault()
        const items = Array.from(e.currentTarget.querySelectorAll('input, a'))
        items[(items.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus()
      }
    }}>
      <Search size={16} />
      <input ref={input} aria-label="Search settings" placeholder="Search settings" value={query}
        onChange={e => setQuery(e.target.value)} />
      {query ? <button aria-label="Clear search" onClick={() => { setQuery(''); input.current.focus() }}><X size={16} /></button> : <kbd>/</kbd>}
      {query.trim() && (
        <div className="settings-results">
          {!results.length && <p role="status" className="p-3">No matching settings</p>}
          {results.map(r => (
            <Link key={r.id} to={r.to} onClick={() => setQuery('')}>
              <span>{r.label}</span><small>{r.group}</small><ChevronRight size={14} />
            </Link>
          ))}
        </div>
      )}
    </div>
  )
}

export default function Settings({ backTo = '/' }) {
  const { tab } = useParams()
  const navigate = useNavigate()
  const { envelope } = useContributions()
  const { isAdmin } = useAuth()
  const { register } = useSettingFocus()
  const [settings, setSettings] = useState(null)
  const [error, setError] = useState(null)
  const [attempt, setAttempt] = useState(0)
  const hasExtensions = envelope.widgets?.some(w => w.slot === 'settings.panels')
  const groups = GROUPS.map(([label, items]) => [label, items.filter(([id, , , , admin]) =>
    (!admin || isAdmin) && (id !== 'extensions' || hasExtensions)
  )])
  const tabs = groups.flatMap(([, items]) => items)
  const [activeId, , , ActivePane] = tabs.find(([id]) => id === tab) || tabs[0]

  useEffect(() => {
    let alive = true
    setError(null)
    api.getSettings()
      .then(r => { if (alive) setSettings(r.settings || {}) })
      .catch(e => { if (alive) setError(e.message || 'Could not load settings') })
    return () => { alive = false }
  }, [attempt])

  const save = useCallback(async patch => {
    const r = await api.updateSettings(patch)
    setSettings(r.settings || {})
    return r.settings
  }, [])

  useEffect(() => {
    if ((settings || error) && tab !== activeId) navigate(`/settings/${activeId}`, { replace: true })
  }, [settings, error, tab, activeId, navigate])

  return (
    <div className="settings-page">
      <header className="settings-top">
        <Link to={backTo} className="settings-back" aria-label="Back to app" title="Back to app">
          <ArrowLeft size={18} />
        </Link>
        <Logo size={30} className="shrink-0" />
        <h1 className="text-lg font-semibold tracking-tight">Settings</h1>
        <SettingsSearch tabs={tabs} isAdmin={isAdmin} settings={settings} />
      </header>
      <div className="settings-layout">
        <nav className="settings-nav" aria-label="Settings">
          {groups.map(([section, items]) => (
            <div key={section}>
              <h2>{section}</h2>
              {items.map(([id, label, Icon]) => (
                <Link key={id} to={`/settings/${id}`} aria-current={id === activeId ? 'page' : undefined}>
                  <Icon size={16} />{label}
                </Link>
              ))}
            </div>
          ))}
        </nav>
        <select className="settings-picker" aria-label="Settings section" value={activeId}
          onChange={e => navigate(`/settings/${e.target.value}`)}>
          {groups.map(([section, items]) => (
            <optgroup label={section} key={section}>
              {items.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </optgroup>
          ))}
        </select>
        <div className="settings-content">
          {error && activeId !== 'api' ? (
            <div role="alert" className="settings-inner space-y-4">
              <p>Could not load settings. {error}</p>
              <button className="settings-button" onClick={() => setAttempt(n => n + 1)}><RotateCw size={15} />Retry</button>
              <Link className="block underline" to="/settings/api">Check browser API key</Link>
            </div>
          ) : !settings && activeId !== 'api' ? (
            <div className="settings-inner space-y-5 motion-safe:animate-pulse" role="status" aria-label="Loading settings">
              <div className="w-40 h-8 bg-hover rounded" /><div className="h-44 bg-hover rounded-xl" />
            </div>
          ) : (
            <ActivePane settings={settings} save={save} register={register} loadError={error}
              onKeySaved={() => setAttempt(n => n + 1)} />
          )}
        </div>
      </div>
    </div>
  )
}
