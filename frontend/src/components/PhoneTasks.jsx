import React, { useEffect, useRef, useState } from 'react'
import { Check, CircleStop, Download, FilePlus2, FlaskConical, Layers, ScanLine, ShieldCheck, Smartphone, X } from 'lucide-react'
import { api } from '../api'
import { Link } from 'react-router-dom'
import TemplateTransfer from './TemplateTransfer'
import PhoneOperations from './PhoneOperations'
import PhoneSetup from './PhoneSetup'
import ActionHealth from './ActionHealth'
import WorkflowLimits from './WorkflowLimits'
import ReaderAccountBinding from './ReaderAccountBinding'
import FeedConnections from './FeedConnections'
import RemoteTemplateAccess from './RemoteTemplateAccess'
import { useAuth } from '../auth/AuthContext'

const sections = {
  setup: [Smartphone, 'Connection setup', 'Check ADB, the active Android user, installed app versions and paired connections on this host.'],
  assign: [Smartphone, 'Assign a phone', 'Check the connected phone and Android user before binding them to this workflow.'],
  operations: [CircleStop, 'Screen activity', 'Check screen reservations and waiting runs in this workspace.'],
  paired: [Smartphone, 'Paired installations', 'Link an enrolled agent to its Android user for heartbeat and Reader checks.'],
  limits: [CircleStop, 'Run limits', 'Choose how much time and work a new run and its child workflows can use together.'],
  health: [ScanLine, 'Action results', 'Compare verified attempts and failures across phones and action revisions.'],
  feeds: [Layers, 'Feed connections', 'Collect articles, shared links, files and Reader reminders in a workspace inbox.'],
  record: [ScanLine, 'Record or repair', 'Choose one element that proves the expected screen is open. This reads the screen without tapping or typing.'],
  reader: [Smartphone, 'Repair Reader action', 'Open an unsaved item in DeviceKit Reader on the selected phone, then inspect its save button.'],
  replay: [FlaskConical, 'Test offline', 'Replay a list of shared checks against recorded layouts or a sample. No phone, app or network request runs.'],
  save: [FilePlus2, 'Save as template', 'Save a private recipe from a saved workflow. Review the fields that will be supplied separately for each copy.'],
  install: [Layers, 'Install or update', 'Choose a version and bind a phone. Updates change only the selected draft. Existing triggers keep using the active version.'],
  transfer: [Download, 'Transfer templates', 'Browse this host’s versioned packages or import a template file. Choose a release to review its actions, dependencies and recorded checks.'],
  remote: [ShieldCheck, 'Remote access', 'Manage the PCs that can request approved templates on this host.'],
  activation: [ShieldCheck, 'Review triggers', 'Automatic runs use the active version. Saving changes only the draft. Manual runs use the draft and may perform real actions.'],
}
const layouts = [
  ['original', 'Reader · original layout'], ['updated', 'Reader · changed layout'],
  ['ambiguous', 'Reader · duplicate marker'], ['login', 'Reader · sign-in screen'],
  ['unsaved', 'Reader · unsaved item'],
  ['other-item', 'Reader · saved marker on another screen'],
  ['shelf', 'Reader · two books on a shelf'], ['reordered-shelf', 'Reader · shelf in reverse order'],
  ['other-book-saved', 'Reader · other book saved'], ['ambiguous-shelf', 'Reader · duplicate item container'],
]
const input = 'w-full min-w-0 bg-body border border-border-alt rounded-md p-2 text-sm text-strong'
const muted = 'text-[rgb(var(--text-secondary))]'
const btn = 'inline-flex items-center gap-2 px-3 py-2 text-xs rounded-md font-semibold border border-border-alt hover:bg-hover disabled:opacity-50'
const primary = 'inline-flex items-center gap-2 px-4 py-2 text-xs rounded-md font-semibold bg-emerald-700 hover:bg-emerald-600 text-white disabled:opacity-50'

function Field({ label, children }) {
  return <label className="grid gap-1.5 text-xs font-medium min-w-0">{label}{children}</label>
}

function Picker({ label, options, value, onChange, disabled }) {
  return <Field label={label}><select className={input} value={value ?? ''} disabled={disabled}
    aria-label={label} onChange={e => onChange(e.target.value)}>
    {options.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
  </select></Field>
}

function Details({ title, value, open = false }) {
  return <details className="border border-main rounded-md bg-body p-2.5" open={open}>
    <summary className="cursor-pointer font-medium">{title}</summary>
    <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(value, null, 2)}</pre>
  </details>
}

function Assessment({ results }) {
  return <ul className="divide-y divide-main">
    {results.map(({check, version, layout, result, expected}, i) =>
      <li key={i} className="py-2 flex flex-wrap justify-between gap-1">
        <span>{check && check + ' v' + version + ' · '}Layout {layout}</span>
        <strong className={(expected === 'rejected' ? result !== 'Verified' : result === 'Verified') ? 'text-accent' : 'text-amber-500'}>
          {expected === 'rejected' && result !== 'Verified' ? 'Rejected as expected · ' : ''}{result}
        </strong>
      </li>)}
  </ul>
}

function TriggerList({ doc }) {
  const nodes = doc?.graph?.nodes?.filter(n => n.type.endsWith('-trigger') && n.type !== 'manual-trigger') || []
  return nodes.length ? nodes.map(n => <p key={n.id} className="break-words">{[n.type, n.config?.event_key, n.config?.expression && n.config.expression+' '+(n.config.timezone || 'UTC'), n.config?.device_id].filter(Boolean).join(' · ')}</p>)
    : <p className={muted}>No automatic graph triggers</p>
}

function AffectedWorkflows({flows}) {
  if (!flows?.length) return null
  return <ul className="space-y-1">{flows.map(flow=><li key={flow.id}>
    <strong>{flow.name}</strong> · {[
      flow.draft && ('draft'+(flow.draft==='child'?' via child':'')),
      flow.active && ('active'+(flow.active==='child'?' via child':'')),
    ].filter(Boolean).join(' and ')}
  </li>)}</ul>
}

function ActionVersions({item, run, reload}) {
  const [version, setVersion] = useState('')
  const [plan, setPlan] = useState(null)
  if (!item || item.history.length < 2) return null
  const selected = version || item.trial?.version || item.selected
  const payload = {item:item.id, version:Number(selected)}
  return <div className="grid gap-2 rounded border border-main p-3">
    <p>Default v{item.selected}{item.trial && ' · '+item.trial.device+' is trying v'+item.trial.version}</p>
    <Picker label="Default action version" value={selected} options={item.history.map((_,i)=>[i+1,'v'+(i+1)])}
      onChange={v=>{setVersion(v);setPlan(null)}}/>
    <button className={btn} disabled={!item.trial && Number(selected)===item.selected} onClick={()=>run(async()=>{
      setPlan(await api.phoneTask('select-action',payload))
    })}>Review default version</button>
    {plan && <><p>New runs on every phone will use v{plan.version}.{plan.prior_trial && ' This ends the current trial.'}</p>
      <AffectedWorkflows flows={plan.affected}/>
      {plan.trial_evidence && <div className="space-y-1">
        <h4 className="font-semibold">Trial results on {plan.prior_trial.device}</h4>
        {Object.entries(plan.trial_evidence.modes).map(([mode,group])=><p key={mode}>
          {mode==='live'?'Live':'Rehearsal'} · {Object.entries(group.states).map(([state,count])=>count+' '+state).join(' · ')}
          {' · '}<Link className="underline" to={'/automations/runs/'+group.latest_run}>Latest run</Link>
          {group.latest_failure && group.latest_failure!==group.latest_run && <> · <Link className="underline" to={'/automations/runs/'+group.latest_failure}>Latest failure</Link></>}
        </p>)}
        {!Object.keys(plan.trial_evidence.modes).length && <p>Run the workflow on the trial phone to collect evidence.</p>}
        {plan.trial_evidence.truncated && <p>Showing the latest 200 observations.</p>}
      </div>}
      <button className={primary} onClick={()=>run(async()=>{
        await api.phoneTask('select-action',{...payload, fingerprint:plan.fingerprint, commit:true})
        setPlan(null);setVersion('');await reload()
      })}>Use v{plan.version} on all phones</button></>}
  </div>
}

function Panel({ tab, data, phones, initialCopy, initialCheck, run, reload, go }) {
  const [args, setArgs] = useState({
    copy: ['save','activation','replay','assign','limits'].includes(tab) ? initialCopy : '',
    item: tab === 'record' ? initialCheck : tab === 'install' ? initialCopy : '',
    sample: tab === 'record' ? 'original' : '',
  })
  const reviewStart = useRef(null)
  const sectionStart = useRef(null)
  const [capture, setCapture] = useState(null)
  const [preview, setPreview] = useState(null)
  const [notice, setNotice] = useState(null)
  const [results, setResults] = useState(null)
  const [filter, setFilter] = useState('')
  const [savedCases, setSavedCases] = useState([])
  const [caseError, setCaseError] = useState('')
  useEffect(() => {
    let active = true
    setSavedCases([])
    setCaseError('')
    if (tab === 'save' && args.copy) {
      api.listWorkflowSamples(args.copy).then(({cases}) => { if (active) setSavedCases(cases) })
        .catch(error => { if (active) setCaseError(error.message) })
    }
    return () => { active = false }
  }, [tab, args.copy])
  const record = tab === 'record'
  const install = tab === 'install'
  const item = data.items.find(x => x.id === args.item)
  const selected = item?.history[item.selected-1]
  const revision = item?.history[(args.version || item.selected)-1]
  const copy = data.copies.find(x => x.id === args.copy)
  const phoneTarget = args.target || 'auto'
  const phoneRequest = {copy:copy?.id, mode:phoneTarget.startsWith('phone/') ? 'fixed' : phoneTarget,
    device:phoneTarget.startsWith('phone/') ? phoneTarget.slice(6) : undefined}
  const plan = preview?.plan
  useEffect(()=>{
    if (plan) reviewStart.current?.scrollIntoView({block:'start'})
    if (notice) sectionStart.current?.scrollIntoView({block:'start'})
  },[plan,notice])

  const change = (values, resetScreen = false) => {
    setArgs(x => ({...x, ...values}))
    setPreview(null)
    setNotice(null)
    setResults(null)
    if (resetScreen) { setCapture(null); setFilter('') }
  }
  const review = op => run(async () => {
    setPreview(null)
    const plan = op === 'activation' ? await api.activation(args.copy) : await api.phoneTask(op,
      op === 'record' ? {...args, observation:capture?.fingerprint} : args)
    setPreview({op, plan})
  })
  const confirm = action => run(async () => {
    const {op, plan} = preview
    setPreview(null)
    const payload = {...args, ...(record && {observation:capture?.fingerprint}), fingerprint: plan.fingerprint, commit: true}
    const result = action ? await api.activation(args.copy, {action, fingerprint: plan.fingerprint})
      : await api.phoneTask(op, payload)
    if (record) change({item: result.id, resource: '', landmark:'', expect:'verified', version_range:undefined, version: undefined}, true)
    const message = action === 'retire' ? 'Triggers retired.' : action ? 'Draft activated.' :
      install ? 'Copy ready in Automations.' : tab === 'save' ? 'Private template saved.' :
        result.template ? 'Check, template and manual workflow saved.' : plan.trial ?
          'Trial version selected for '+plan.trial.device+'.' : 'Shared version selected for new runs.'
    setNotice({message, id: result.automation_id})
    await reload()
  })
  const items = data.items.filter(x => x.kind === (record ? 'check' : 'template'))
  const pickItem = <Picker label={record ? 'Shared check' : 'Private template'}
    options={[[ '', record ? 'Record a new check' : install ? 'Choose a template' : 'Create a new template' ],
      ...items.map(x => [x.id, x.history[x.selected-1].name+' · v'+x.selected])]}
    value={args.item} onChange={item => change({item, name:'', version:undefined, resource:'', landmark:'', within:undefined, expect:'verified',
      version_range:undefined, inputs:{}, ...(install && {copy:'', device:'', child_bindings:{}})}, true)} />
  const pickCopy = <Picker label="Saved workflow" value={args.copy}
    options={[[ '', install ? 'Install a new copy' : 'Choose a workflow' ],
      ...data.copies.filter(x => !install || x.source?.id === item?.id)
        .map(x => [x.id, [x.name, x.assignment?.device || x.source?.device, x.source && 'v'+x.source.version, x.edited && 'edited',
          tab === 'assign' && x.id.slice(0,8)].filter(Boolean).join(' · ')])]}
    onChange={id => {
      const source = data.copies.find(c => c.id === id)?.source
      change({copy:id, case_ids:[], ...(install && {device:source?.device || '', inputs:{}, child_bindings:
        Object.fromEntries(Object.entries(source?.children || {}).map(([role, pin]) => [role, pin.workflow]))})})
    }} />
  const pickVersion = item && <Picker label="Version" value={args.version || item.selected}
    options={item.history.map((x,i)=>[i+1, 'v'+(i+1)+(record && item.selected === i+1 ? ' · in use' : '')])}
    onChange={version=>change({version:Number(version), inputs:{}, child_bindings:{}})} />
  const pickName = <Field label={record ? 'Check name' : 'Template name (included in exports)'}>
    <input maxLength={80} className={input} placeholder={record ? 'Item saved' : 'Daily edition'}
      value={args.name || ''} onChange={e=>change({name:e.target.value})}/>
  </Field>
  const readScreen = () => run(async () => {
    change({resource:''},true)
    setCapture(await api.phoneTask('capture', args))
  })

  return <section ref={sectionStart} className="min-w-0 scroll-mt-16 p-5 space-y-4 text-xs leading-relaxed">
    <div><h3 className="text-lg font-semibold tracking-tight mb-1">{sections[tab][1]}</h3>
      <p className={muted}>{sections[tab][2]}</p></div>
    {notice && <div role="status" className="border border-main rounded-md bg-accent/10 px-3 py-2 space-y-2">
      <p className="flex items-center gap-2"><Check size={16}/>{notice.message}</p>
      {record && notice.id && <button className={btn} onClick={()=>go('replay',notice.id)}>Test this workflow</button>}
    </div>}
    {tab === 'transfer' && <TemplateTransfer initialId={initialCopy} items={data.items} run={run} reload={reload} install={id => go('install', id)}/>}
    {tab === 'operations' && <PhoneOperations/>}
    {tab === 'setup' && <PhoneSetup run={run} go={go}/>}
    {tab === 'limits' && <>{pickCopy}{copy && <WorkflowLimits key={copy.id} workflowId={copy.id}/>}</>}
    {tab === 'feeds' && <FeedConnections onChange={reload} onReviewPackage={key=>go('transfer',key)} installations={data.agent_screens || []}/>}
    {tab === 'paired' && <>
      <Picker label="Connected phone" value={args.device} options={[[ '', 'Choose a phone' ], ...phones]}
        onChange={device=>change({device, inspection:null, remove:null})}/>
      <button className={btn} disabled={!args.device} onClick={()=>run(async()=>{
        const inspection=await api.phoneTask('agent-screen',{mode:'inspect',device:args.device})
        change({inspection,remove:null})
      })}>Inspect paired installation</button>
      {args.inspection && <div className="space-y-2"><p>Android user {args.inspection.android_user} · agent build {args.inspection.version_code}</p>
        <button className={primary} onClick={()=>run(async()=>{
          await api.phoneTask('agent-screen',{mode:'link',device:args.device,fingerprint:args.inspection.fingerprint})
          change({inspection:null});await reload()
        })}>Link this installation</button></div>}
      {(data.agent_screens || []).map(link=><div className="space-y-2 border-t border-main pt-3" key={link.id}>
        <p>{link.device} · Android user {link.android_user} · agent build {link.version_code}</p>
        <details><summary className="cursor-pointer">Run a Reader check over Wi-Fi</summary>
          <p className="mt-2">Connect the phone for setup. In the installed Windows host directory, replace PRIVATE_IP with this PC’s private address, run the command, then tap Allow Reader checks on the phone.</p>
          <code className="block break-all select-all py-2">DeviceKit.cmd reader-session start {link.id} --host PRIVATE_IP</code>
          <p>Run the Reader agent status template while the session is open. End access on the phone or with <code>DeviceKit.cmd reader-session stop</code>.</p>
        </details>
        {args.remove===link.id ? <div className="space-y-2"><p>Workflows using this link will require a new binding.</p>
          <button className={btn} onClick={()=>run(async()=>{
            await api.phoneTask('agent-screen',{mode:'unlink',id:link.id});change({remove:null});await reload()
          })}>Confirm unlink</button> <button className={btn} onClick={()=>change({remove:null})}>Keep link</button></div> :
          <button className={btn} onClick={()=>change({remove:link.id,inspection:null})}>Unlink</button>}
      </div>)}
    </>}
    {tab === 'health' && <ActionHealth repair={group=>go(group.check_id?'record':'reader', initialCopy, group.check_id || '')}/>}
    {tab === 'remote' && <RemoteTemplateAccess/>}
    {tab === 'reader' && <>
      <Picker label="Reader phone" value={args.device} options={[[ '', 'Choose a phone' ], ...phones]}
        onChange={device => change({device, trial_device:''})}/>
      {args.device && <Picker label="Apply Reader repair to" value={args.trial_device || ''}
        options={[[ '', 'All phones' ], [args.device, 'Only '+args.device]]}
        onChange={trial_device => change({trial_device})}/>}
      <button className={btn} disabled={!args.device} onClick={() => review('repair-reader')}>Inspect save button</button>
      <ActionVersions item={data.items.find(x=>x.kind==='reader-save')} run={run} reload={reload}/>
    </>}
    {tab === 'assign' && <>
      {pickCopy}
      <p>Assigned phone · {copy?.assignment?.name || copy?.assignment?.device || copy?.source?.device || 'Choose at run time'}
        {copy?.assignment?.android_user != null && ` · Android user ${copy.assignment.android_user}`}</p>
      <Picker label="Phone selection" value={args.target || 'auto'}
        options={[[ 'auto', 'Choose the only eligible phone' ], ...phones.map(([k,v])=>['phone/'+k,v]), ['clear','Clear workflow assignment']]}
        onChange={target=>change({target})}/>
      {phoneTarget !== 'clear' && <>
        <button className={btn} disabled={!copy} onClick={() => run(async () => {
          setResults(null)
          setResults(await api.phoneTask('phone-readiness', phoneRequest))
        })}>Check phone readiness</button>
        {results && <div className="space-y-2 rounded border border-main p-3">
          <strong>{results.readiness.ready ? 'Ready to bind' : 'Phone needs attention'}</strong>
          <p>{results.device} · Android user {results.readiness.android_user ?? 'unknown'} · Foreground user {results.readiness.foreground_user ?? 'unknown'}</p>
          <p>{results.readiness.locked === false ? 'Unlocked' : results.readiness.locked ? 'Locked' : 'Lock state unknown'}
            {results.readiness.free_bytes != null && ` · ${(results.readiness.free_bytes / 2**30).toFixed(1)} GiB free`}</p>
          {Object.entries(results.readiness.packages || {}).map(([pkg, version]) =>
            <p key={pkg}>{pkg} · {version == null ? 'unavailable' : 'version code ' + version}</p>)}
          {results.readiness.blockers.map(b => <p key={b}>{b}</p>)}
          {results.readiness.ready && <Field label="Phone binding name"><input maxLength={80} className={input}
            placeholder={`Android user ${results.readiness.android_user}`} value={args.bindingName || ''}
            onChange={e => setArgs(x => ({...x, bindingName:e.target.value}))}/></Field>}
        </div>}
      </>}
      <button className={primary} disabled={!copy || (phoneTarget !== 'clear' && !results?.readiness.ready)} onClick={()=>run(async()=>{
        const result = await api.phoneTask('assign-phone', {...phoneRequest, name:args.bindingName,
          fingerprint:phoneTarget === 'clear' ? undefined : results.fingerprint})
        setNotice({message:result.assignment?'Assigned to '+result.assignment.device:'Workflow assignment cleared.'})
        setResults(null)
        await reload()
      })}>Save assignment</button>
      {copy?.assignment?.android_user != null && <ReaderAccountBinding key={copy.id} workflow={copy}
        run={run} reload={reload}/>}
    </>}
    {record && <>
      {pickItem}
      {selected ? <div className="border-l-2 border-accent pl-3 space-y-1 break-all">
        <p>{selected.package} · v{item.selected}</p><p className={muted}>Check ID {item.id}</p>
        {selected.selectors.map(s=><code key={s} className="block">{s}</code>)}
        {selected.landmarks?.map(s=><p key={s}>Required landmark · <code>{s}</code></p>)}
        {selected.version_range && <p>Supported app version codes {selected.version_range.join('–')}</p>}
      </div> : pickName}
      {item?.history.length > 1 && <div className="flex items-end gap-3">
        {pickVersion}<button className={btn} disabled={!args.version || args.version === item.selected}
          onClick={()=>review('select')}>Review version switch</button>
      </div>}
      {item && <Picker label="Apply check repair to" value={args.trial_device || ''}
        options={[[ '', 'All phones' ], ...phones.map(([id])=>[id,'Only '+id])]}
        onChange={trial_device=>change({trial_device})}/>}
      {item?.trial && <ActionVersions key={item.id} item={item} run={run} reload={reload}/>}
      <Picker label="Screen source" value={args.device ? 'phone/'+args.device : args.sample}
        options={[...layouts.map(([k,v])=>[k,'Sample · '+v]), ...phones.map(([k,v])=>['phone/'+k,'Phone · '+v])]}
        onChange={source => change({device:source.startsWith('phone/') ? source.slice(6):'', sample:source.startsWith('phone/') ? '':source,
          resource:'', landmark:'', version_range:undefined},true)} />
      <button className={btn} onClick={readScreen}><ScanLine size={15}/>{args.device ? 'Read phone screen' : 'Load sample screen'}</button>
      {!item && args.within && <button className={btn} onClick={()=>run(async()=>{
        change({within:undefined,resource:'',landmark:''},true)
        setCapture(await api.phoneTask('capture',{...args,within:undefined}))
      })}>Return to whole screen</button>}
      {args.device && <button className={btn} onClick={() => run(async () => {
        change({resource:''}, true)
        setCapture(await api.phoneTask('inspect-layout', {device:args.device, item:args.item, within:args.within, expected_package:selected?.package}))
      })}>Pick from a screen image</button>}
      {capture && <div className="space-y-2">
        <p className="font-medium break-all">{capture.screen.package} {capture.result && '· '+capture.result}</p>
        {capture.screen.version_code != null && <p>App version code {capture.screen.version_code}</p>}
        {capture.screen.within && <p>Item container · <code>{capture.screen.within}</code> · {capture.screen.scope_count} matches</p>}
        {!item && !args.within && <Picker label="Look inside an item container" value=""
          options={[[ '', 'Whole screen' ], ...Object.entries(capture.screen.resources).filter(([,n])=>n===1).map(([id])=>[id,id])]}
          onChange={within=>run(async()=>{
            change({within, resource:'',landmark:''},true)
            setCapture(await api.phoneTask('capture',{...args,within}))
          })}/>}
        {item && <Picker label="Expected layout outcome" value={args.expect || 'verified'}
          options={[[ 'verified','Verify this layout' ],[ 'rejected','Reject this layout' ]]}
          onChange={expect=>change({expect})}/>}
        {args.expect !== 'rejected' && <>
        {!!capture.suggestions?.length && <section className="space-y-2" aria-label="Suggested repairs">
          <h4 className="font-semibold">Suggested replacements</h4>
          {capture.suggestions.map(suggestion => <div key={suggestion.resource}>
            <button type="button" className={btn} onClick={() => change({resource:suggestion.resource})}>
              Select {suggestion.resource.split('/').pop()}
            </button>
            <p className={muted}>Shares a name with {suggestion.previous.split('/').pop()} · {suggestion.passing_layouts} passing layouts
              {suggestion.rejected_layouts ? ' · '+suggestion.rejected_layouts+' rejected layouts' : ''}</p>
          </div>)}
        </section>}
        {capture.layout && <div className="relative mx-auto max-w-full overflow-hidden rounded border border-main"
          style={{width:Math.min(420, 480 * capture.layout.width / capture.layout.height), aspectRatio:capture.layout.width+'/'+capture.layout.height}}>
          <img className="block w-full h-full" src={capture.layout.image} alt="Captured phone screen"/>
          {[...capture.layout.elements].sort((a,b) => {
            const area = ([x,y,r,d]) => (r-x)*(d-y)
            return area(b.bounds)-area(a.bounds)
          }).map(({resource,bounds:[x,y,r,d]}, i) => <button type="button" key={i}
            aria-label={'Select on screen '+resource} title={resource} disabled={capture.screen.resources[resource]!==1}
            className={'absolute border hover:bg-emerald-400/30 focus-visible:bg-emerald-400/40 '+
              (args.resource===resource?'border-emerald-400 bg-emerald-400/20':'border-slate-400/40')}
            style={{left:(x/capture.layout.width*100)+'%',top:(y/capture.layout.height*100)+'%',
              width:((r-x)/capture.layout.width*100)+'%',height:((d-y)/capture.layout.height*100)+'%'}}
            onClick={() => change({resource})}/>)}
        </div>}
        <p className={muted}>Select a unique resource ID. DeviceKit keeps IDs and counts for these layouts. Check them for private data.</p>
        {Object.keys(capture.screen.resources).length > 8 && <input className={input} aria-label="Filter resource IDs" placeholder="Filter resource IDs" value={filter} onChange={e=>setFilter(e.target.value)} />}
        <div className="max-h-48 overflow-y-auto border border-main rounded-md divide-y divide-main">
          {Object.entries(capture.screen.resources).filter(([key])=>key.includes(filter)).map(([key,n])=>
            <label key={key} className={'flex items-center gap-3 px-3 py-2 cursor-pointer '+(args.resource===key?'bg-accent/15':'hover:bg-hover')}>
              <input type="radio" name="resource" aria-label={key} checked={args.resource===key} disabled={n!==1}
                onChange={()=>change({resource:key})}/>
              <code className="flex-1 break-all">{key}</code><span className={muted}>{n}×</span>
            </label>)}
        </div>
        {args.resource && <Picker label="Additional required landmark" value={args.landmark || ''}
          options={[[ '', 'Use current landmarks' ], ...Object.entries(capture.screen.resources)
            .filter(([key,n])=>n===1 && key!==args.resource && !selected?.selectors.includes(key))
            .map(([key])=>[key,key])]} onChange={landmark=>change({landmark})}/>}
        {capture.screen.version_code != null && <label className="flex gap-2 items-center">
          <input type="checkbox" checked={Boolean(args.version_range)} onChange={e=>change({
            version_range:e.target.checked ? [Math.min(...(selected?.version_range || []), capture.screen.version_code),
              Math.max(...(selected?.version_range || []), capture.screen.version_code)] : undefined})}/>
          {selected?.version_range ? 'Include the observed version in the supported range' : 'Restrict the check to the observed app version'}
        </label>}
        </>}
        <button className={btn} disabled={(args.expect !== 'rejected' && !args.resource) || (!item && !args.name?.trim())}
          onClick={()=>review('record')}>{args.expect === 'rejected' ? 'Test rejected layout' : item ? 'Test repair' : 'Preview check'}</button>
      </div>}
    </>}
    {tab === 'replay' && <>
      {pickCopy}
      <Picker label="Test data" value={args.sample} options={[[ '', 'All recorded layouts' ],...layouts]}
        onChange={sample=>change({sample})}/>
      <button className={primary} disabled={!copy} onClick={()=>run(async()=>{
        setResults(null)
        setResults((await api.phoneTask('replay',args)).results)
      })}>Replay checks</button>
      {results && <Assessment results={results} />}
    </>}
    {tab === 'save' && <>
      {pickCopy}{pickItem}{pickName}
      {caseError && <p role="status">{caseError}</p>}
      {!!savedCases.length && <fieldset className="space-y-1"><legend>Include sample cases in this template</legend>
        <p className={muted}>Selected cases travel with the exported package. Use sample data you can share.</p>
        {savedCases.map(test => <label key={test.id} className="flex items-center gap-2">
          <input type="checkbox" checked={(args.case_ids || []).includes(test.id)} onChange={event => {
            const ids = args.case_ids || []
            change({case_ids:event.target.checked ? [...ids, test.id] : ids.filter(id => id !== test.id)})
          }}/>{test.name}
        </label>)}
      </fieldset>}
      <button className={btn} disabled={!copy || !args.name?.trim()} onClick={()=>review('save')}>Preview template</button>
    </>}
    {install && <>
      {pickItem}
      {!items.length && <p className={muted}>Record a check or save a workflow as a template first.</p>}
      {item && <>
        {pickVersion}{pickCopy}
        {revision.account_role==='reader-profile' && <p>Before running this copy, use Assign a phone to bind its Android user and active Reader profile.</p>}
        <Picker label="Phone binding" disabled={!!copy} value={args.device}
          options={[[ '', 'Choose at run time' ],...phones,
            ...(args.device && !phones.some(([k])=>k===args.device) ? [[args.device,args.device+' · offline']]:[])]}
          onChange={device=>change({device})} />
        {copy && <p>Re-enter local inputs for this version. Review any removed values before applying.</p>}
        {Object.entries(revision.children || {}).map(([role, dep]) => {
          const eligible = data.copies.filter(c => !c.edited && c.source?.origin?.sha256 === dep.sha256)
          return <div key={role}><Picker label={role + ' · ' + dep.slug + ' release ' + dep.release}
            value={args.child_bindings?.[role]} onChange={id => change({child_bindings:{...args.child_bindings, [role]:id}})}
            options={[[ '', 'Choose an installed copy' ], ...eligible.map(c => [c.id,
              [c.name, c.assignment?.name || c.source.device, c.id.slice(0,8)].filter(Boolean).join(' · ')])]} />
            {!eligible.length && <p>Import and install the required child release in this workspace first.</p>}</div>
        })}
        {Object.entries(revision.inputs).map(([path,field])=>{
          const set = val=>change({inputs:{...args.inputs,[path]:field.type==='number' && val!=='' ? Number(val): val}})
          const label = 'Step '+path.replace('.', ' · ')+(field.required?'':' (optional)')
            if (field.type === 'reader-reminder-source') return <Picker key={path} label={label} value={args.inputs?.[path]}
              options={[[ '', 'Choose a Reader reminders connection' ], ...(data.feeds || []).filter(f=>f.kind==='reader-reminders').map(f=>[f.id,f.name])]} onChange={set}/>
            if (field.type === 'reader-account') return <Picker key={path} label={label} value={args.inputs?.[path]}
              options={[[ '', 'Choose a named Reader profile' ], ...(data.reader_accounts || []).map(a=>[a.id,a.name])]} onChange={set}/>
            if (field.type === 'agent-screen') return <Picker key={path} label={label} value={args.inputs?.[path]}
              options={[[ '', 'Choose a paired installation' ], ...(data.agent_screens || []).map(c=>[c.id,c.device+' · user '+c.android_user])]} onChange={set}/>
            if (field.type === 'workflow') return <Picker key={path} label={label} value={args.inputs?.[path]}
              options={[[ '', 'Choose a follow-up workflow' ], ...data.copies.map(c=>[c.id,c.name])]} onChange={set}/>
            if (field.type === 'feed') return <Picker key={path} label={label} value={args.inputs?.[path]}
            options={[[ '', 'Choose a feed connection' ], ...(data.feeds || []).map(f=>[f.id,f.name])]} onChange={set}/>
          return field.options ? <Picker key={path} label={label} value={args.inputs?.[path]}
            options={[[ '', 'Choose a value' ],...field.options.map(x=>[x,x])]} onChange={set}/> :
            <Field key={path} label={label}><input type={field.type==='number'?'number':'text'} className={input}
              value={args.inputs?.[path] ?? ''} onChange={e=>set(e.target.value)}/></Field>
        })}
        <Details title="Portable template" value={revision} />
        <div className="flex flex-wrap gap-2">
          <button className={btn} onClick={()=>review('install')}>Compare and review</button>
          <button className={btn} onClick={()=>go('transfer', item.id)}><Download size={15}/> Export package</button>
          <a className={btn} download="devicekit-recipe.json" title="Local recipe with workspace check references"
            href={'data:application/json;charset=utf-8,'+encodeURIComponent(JSON.stringify({
              name:revision.name, inputs:revision.inputs, steps:revision.steps, graph:revision.graph,
              ...(revision.children && {children:revision.children}),
              ...(revision.account_role && {account_role:revision.account_role}),
            },null,2))}>Export recipe</a>
        </div>
      </>}
    </>}
    {tab === 'activation' && <>
      {pickCopy}
      <button className={btn} disabled={!copy} onClick={()=>review('activation')}>Compare draft and active</button>
    </>}
    {plan && <div ref={reviewStart} className="scroll-mt-16"/>}
    {plan && (tab === 'activation' ? <div className="space-y-3">
      {plan.blocker && <p role="alert" className="text-err">{plan.blocker}</p>}
      <strong>{!plan.active?'No active version':plan.active_fingerprint===plan.draft_fingerprint?'Draft matches active version':'Draft has unpublished changes'}</strong>
      <p>Webhook · {plan.hook_owner || 'off'} {plan.cron && ' · '+(plan.cron.enabled?'Enabled':'Paused')+' cron '+plan.cron.cron+' '+(plan.cron.timezone || 'UTC')}</p>
      {plan.schedule_preview && <div>
        <strong>Next five starts · {plan.schedule_preview.calendar.timezone}</strong>
        <ul>{plan.schedule_preview.occurrences.map(next=><li key={next.utc}>
          <time dateTime={next.utc}>{next.local.replace('T',' ')}</time></li>)}</ul>
        <p className={muted}>Missing local times are skipped. Repeated local times run at the first occurrence.</p>
      </div>}
      {plan.intervals.map(x=><p key={x.id}>{x.enabled?'Enabled':'Paused'} · every {x.interval_minutes} min · {x.device_id}</p>)}
      {plan.active && <><TriggerList doc={plan.active}/><Details title="Active version" value={plan.active}/></>}
      <TriggerList doc={plan.draft}/><Details title="Saved draft" value={plan.draft} open/>
      <p>Activation uses this draft for enabled intervals and graph triggers. Retirement revokes hooks, clears graph triggers and disables intervals. Queued runs are unchanged.</p>
      <div className="flex flex-wrap gap-2">
        <button className={primary} disabled={Boolean(plan.blocker)} onClick={()=>confirm('publish')}>Activate this draft</button>
        {plan.active && <button className={btn} onClick={()=>confirm('retire')}><CircleStop size={14}/>Retire all triggers</button>}
      </div>
    </div> : <div className="space-y-3 border-t border-main pt-4">
      <strong>Review v{plan.version || plan.source.version}</strong>
      {tab === 'reader' && <>
        <p>New save button on <strong>{plan.item}</strong> · <code>{plan.after.at(-1)}</code></p>
        <p>{plan.affected.length} workflows use this action. New runs {plan.trial ? 'on '+plan.trial.device+' ' : ''}will use v{plan.version}.</p>
        <AffectedWorkflows flows={plan.affected}/>
      </>}
      {record && <>
        <Assessment results={plan.results.map((result,i)=>({layout:i+1,result}))}/>
        {plan.rejected_results?.length > 0 && <Assessment results={plan.rejected_results.map((result,i)=>({
          layout:plan.results.length+i+1,expected:'rejected',result}))}/>}
        {item ? <><p>Applies to future runs of {plan.affected.length} workflows{plan.trial ? ' on '+plan.trial.device : ', including active versions'}.</p><AffectedWorkflows flows={plan.affected}/></> :
          <p>Creates a shared check, a private template and a manual workflow.</p>}
      </>}
      {plan.before && <Details title="Before" value={plan.before} open={install}/>}
      <Details title={install?'Local draft':'What will be saved'} value={plan.after} open/>
      <button className={primary} onClick={()=>confirm()}>
        {record ? (item?'Use this version':'Save check and workflow') :
          tab === 'reader' ? 'Apply shared repair' : install ? (copy?'Update this draft':'Install copy') : 'Save private template'}
      </button>
    </div>)}
  </section>
}

export default function PhoneTasks({onClose, onChange, initialTab='record', copyId='', initialCheck=''}) {
  const {isAdmin} = useAuth()
  const available = Object.entries(sections).filter(([key])=>!['remote','paired','setup'].includes(key) || isAdmin)
  const modal = useRef(null)
  const [data,setData] = useState(null)
  const [phones,setPhones] = useState([])
  const [tab,setTab] = useState(initialTab)
  const [id,setId] = useState(copyId)
  const [check,setCheck] = useState(initialCheck)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const go = (key, copy = id, checkId = '') => {setError('');setTab(key);setId(copy);setCheck(checkId);modal.current.scrollTop=0}
  const run = async fn=>{
    setBusy(true)
    setError('')
    try {await fn()} catch (e) {setError(e.message)} finally {setBusy(false)}
  }
  const reload = async ()=>{ setData(await api.phoneLibrary()); onChange?.() }
  useEffect(()=>{
    const dialog = modal.current
    dialog.showModal()
    run(async()=>setData(await api.phoneLibrary()))
    api.getDevices().then(r=>setPhones((r.devices||[]).map(x=>[x.device_id,x.device_id]))).catch(()=>setPhones([]))
    return ()=>dialog.close()
  },[])
  return <dialog ref={modal} aria-labelledby="tasks-title"
    onCancel={e=>{e.preventDefault();if (!busy) onClose()}}
    className="m-auto w-[95vw] max-w-3xl max-h-[90dvh] p-0 bg-card border border-border-alt rounded-xl text-strong shadow-xl backdrop:bg-black/70">
    <header className="sticky top-0 z-10 bg-card border-b border-main px-5 py-3">
      <div className="flex items-center justify-between">
        <h2 id="tasks-title" className="flex items-center gap-2 text-sm font-semibold"><Smartphone size={17}/> Phone tasks</h2>
        <button aria-label="Close phone tasks" disabled={busy} onClick={onClose} className="rounded p-1 hover:bg-hover"><X size={18}/></button>
      </div>
      {error && <p role="alert" className="text-xs pt-2 text-amber-500">{error}</p>}
    </header>
    {data ? <fieldset disabled={busy} className="min-w-0 sm:grid sm:grid-cols-[200px_minmax(0,1fr)] sm:min-h-[400px]">
      <nav className="bg-card-alt border-b sm:border-b-0 sm:border-r border-main p-3">
        <div className="sm:hidden"><Picker label="Task" options={available.map(([k,v])=>[k,v[1]])} value={tab} onChange={go}/></div>
        <div className="hidden sm:block space-y-1">
          <p className={'px-2 py-2 text-xs '+muted}>Private workspace library</p>
          {available.map(([key,[Icon,label]])=><button key={key} onClick={()=>go(key)}
            aria-current={tab===key} className={'w-full flex gap-2.5 items-center rounded-md p-2.5 text-xs font-medium '+(tab===key?'bg-accent/15':'hover:bg-hover')}>
            <Icon size={16} className={tab===key?'text-accent':muted}/>{label}
          </button>)}
        </div>
      </nav>
      <Panel key={tab} {...{tab,data,phones,run,reload,go}} initialCheck={check} initialCopy={id}/>
    </fieldset> : <p className="p-5 text-sm">{error?'Check the backend version.':'Loading workspace…'}</p>}
  </dialog>
}
