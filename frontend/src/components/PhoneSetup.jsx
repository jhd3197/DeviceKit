import { useState } from 'react'
import { api } from '../api'

const button = 'rounded-md border border-border-alt px-3 py-2 font-semibold hover:bg-hover disabled:opacity-50'
const labels = {
  mark_read:'Mark an item read', agent_item_check:'Check item state over Wi-Fi', reminder_collection:'Collect reminders',
}
const account = {
  verified:'Verified', unnamed:'Choose a local name under Assign a phone',
  unconfirmed:'Open Reader and select the intended profile', phone_not_ready:'Wake and unlock this Android user',
  unsupported:'Requires Reader 3 or later',
}

export default function PhoneSetup({run, go}) {
  const [report, setReport] = useState(null)
  const [device, setDevice] = useState('')
  const refresh = selected => run(async () => {
    const next = await api.phoneTask('phone-setup',selected ? {device:selected} : {})
    setReport(next)
  })
  const phone = report?.selection
  const inspected = phone?.state === 'inspected'
  const rows = inspected ? [
    ['Android user',phone.android_user ?? 'Unknown'],
    ['Display',phone.locked === true ? 'Locked' : phone.awake === false ? 'Asleep' :
      phone.locked === false && phone.awake === true ? 'Awake and unlocked' : 'Unknown'],
    ['Available storage',phone.free_bytes == null ? 'Unknown' : (phone.free_bytes / 2**30).toFixed(1)+' GiB'],
    ['Reader version code',phone.packages['org.devicekit.reader'] ?? 'Unavailable'],
    ['Agent version code',phone.packages['com.devicekit.agent'] ?? 'Unavailable'],
    ['Active Reader profile',phone.profile_names.join(', ') || account[phone.reader_profile]],
    ['Phone clock',phone.clock_offset_seconds == null ? 'Unknown' :
      Math.abs(phone.clock_offset_seconds) <= 2 ? 'Within two seconds of the host' :
      Math.abs(phone.clock_offset_seconds)+' seconds '+(phone.clock_offset_seconds > 0 ? 'ahead of' : 'behind')+' the host'],
  ] : []

  return <div className="space-y-4">
    <button className={button} onClick={()=>refresh(device)}>{report ? 'Refresh setup check' : 'Check connections'}</button>
    {report && <>
      {report.adb !== 'available' ? <p>Install Android SDK Platform-Tools, then refresh this check.</p> :
        !report.devices.length ? <p>ADB found no phones. Connect a phone with USB debugging enabled or pair it with wireless debugging.</p> :
        <label className="grid gap-1.5 font-medium">Phone to inspect
          <select aria-label="Phone to inspect" className="rounded-md bg-body border border-border-alt p-2" value={device} onChange={event=>{
            const name = event.target.value
            setDevice(name)
            setReport(old=>({...old,selection:null}))
            refresh(name)
          }}>
            <option value="">Choose a connected phone</option>
            {report.devices.map(d=><option key={d.id} value={d.id}>{d.id} · {d.transport} · {d.state}</option>)}
          </select>
        </label>}
      {phone?.guidance && <p role="status">{phone.guidance}</p>}
      {inspected && <>
        <dl className="grid grid-cols-[minmax(7rem,1fr)_2fr] gap-x-3 gap-y-2 rounded border border-main p-3">
          {rows.map(([label,value])=><div key={label} className="contents"><dt>{label}</dt><dd className="font-medium">{value}</dd></div>)}
        </dl>
        {phone.blockers.map(reason=><p key={reason}>{reason}</p>)}
        {Math.abs(phone.clock_offset_seconds) >= 55 && <p>Enable automatic time on the phone and host before checking the pairing again.</p>}
        <div><h4 className="font-semibold">Reader version compatibility</h4>
          <ul className="mt-1 space-y-1">{Object.entries(phone.supported_versions).map(([key,supported])=>
            <li key={key}>{labels[key]} · {supported ? 'Supported' : 'Unavailable'}</li>)}</ul></div>
        <button className={button} onClick={()=>go('assign')}>Assign a phone</button>
      </>}
      {report.paired.length > 0 && <div><h4 className="font-semibold">Paired in this workspace</h4>
        <ul className="mt-2 space-y-2">{report.paired.map((link,i)=><li key={i}>{link.device} · Android user {link.android_user}<br/>
          Heartbeat {link.heartbeat === 'recent' ? 'recent' : link.heartbeat === 'relink' ? 'requires a new link' : 'stale'} · Reader session {link.reader_session.replaceAll('_',' ')}</li>)}</ul>
      </div>}
    </>}
  </div>
}
