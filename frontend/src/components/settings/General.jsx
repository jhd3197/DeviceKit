// General settings pane (plan 12): instance name + default device timeout.
import React from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, MonitorPlay, Palette, Package, Sparkles } from 'lucide-react'
import { Pane, Field, TextInput, NumberInput, SaveBar } from './fields'
import { usePaneForm } from './usePaneForm'

const KEYS = ['general.instance_name', 'general.default_device_timeout']

export default function General({ settings, save, register }) {
  const reg = register || (() => ({}))
  const f = usePaneForm(settings, KEYS, save)

  const theme = settings['appearance.theme'] || 'dark'
  const shortcuts = [
    ['appearance', Palette, 'Appearance', theme[0].toUpperCase() + theme.slice(1) + ' theme'],
    ['streaming', MonitorPlay, 'Streaming', `${settings['streaming.default_fps']} fps · ${settings['streaming.default_quality']}% quality`],
    ['ai', Sparkles, 'AI models', settings['ai.backend'] === 'hub' ? 'Prompture Hub' : 'Direct providers'],
    ['bundles', Package, 'Debug bundles', `Keep for ${settings['bundles.retention_days']} days`],
  ]

  return (
    <Pane title="General" description="Set the name and command defaults for this DeviceKit instance.">
      <div className="settings-group">
        <Field
          label="Instance name"
          help="Identifies this installation in About. Change the app name and logo in Appearance."
          htmlFor="instance-name"
          register={reg('instance-name')}
        >
          <TextInput
            id="instance-name"
            value={f.draft['general.instance_name']}
            onChange={(v) => f.set('general.instance_name', v)}
            placeholder="DeviceKit"
          />
        </Field>

        <Field
          label="Default device timeout"
          help="How long to wait for an agent to respond when a command has no timeout. Use 1–300 seconds."
          htmlFor="device-timeout"
          register={reg('device-timeout')}
        >
          <NumberInput
            id="device-timeout"
            value={f.draft['general.default_device_timeout']}
            onChange={(v) => f.set('general.default_device_timeout', v)}
            min={1}
            max={300}
            suffix="seconds"
          />
        </Field>
      </div>

      <section className="pt-2">
        <h3 className="mb-3 font-semibold text-strong">Current defaults</h3>
        <div className="settings-group">
          {shortcuts.map(([tab, Icon, label, summary]) => (
            <Link key={tab} to={`/settings/${tab}`} className="settings-shortcut">
              <Icon size={17} />{label}<span>{summary}</span><ChevronRight size={15} />
            </Link>
          ))}
        </div>
      </section>

      <SaveBar error={f.error} dirty={f.dirty} saving={f.saving} savedAt={f.savedAt} onSave={f.persist} onReset={f.reset} />
    </Pane>
  )
}
