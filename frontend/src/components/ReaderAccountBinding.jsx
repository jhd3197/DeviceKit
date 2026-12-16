import {useState} from 'react'
import {api} from '../api'

export default function ReaderAccountBinding({workflow, run, reload}) {
  const account = workflow.assignment.app_account
  const [name, setName] = useState('')
  const [review, setReview] = useState(null)
  const [clear, setClear] = useState(false)
  const button = 'rounded border border-border-alt px-3 py-2 font-semibold disabled:opacity-50'
  const request = (mode, args) => api.phoneTask('app-account', {copy:workflow.id, mode, ...args})
  return <section className="space-y-2 border-t border-main pt-3">
    <h4 className="font-semibold">Reader account</h4>
    {account ? <p>Bound account · {account.name}</p> : <p>This workflow can use any Reader profile on its assigned Android user.</p>}
    <p>Open Reader v3 and select the intended profile. Give it a local name to use this account in other workflows.</p>
    <label className="grid gap-1">Local account name
      <input value={name} maxLength={80} className="rounded border border-border-alt bg-body p-2"
        onChange={e=>{setName(e.target.value);setReview(null);setClear(false)}}/>
    </label>
    <button className={button} disabled={!name.trim()} onClick={()=>run(async()=>{
      setReview(null); setClear(false); setReview(await request('inspect', {name}))
    })}>Inspect Reader account</button>
    {review && <div className="space-y-2">
      <p>{review.existing ? 'Matched the saved account' : 'Found an active Reader profile'} · {review.name}</p>
      <button className={button} onClick={()=>run(async()=>{
        await request('bind', {name, fingerprint:review.fingerprint})
        setReview(null); setName(''); await reload()
      })}>Bind this account</button>
    </div>}
    {account && <button className={button} onClick={()=>setClear(!clear)}>Remove account binding</button>}
    {clear && account && <div className="space-y-2">
      <p>Future runs will be able to use any Reader profile on this Android user.</p>
      <button className={button} onClick={()=>run(async()=>{
        await request('clear', {account_id:account.id})
        setClear(false); setReview(null); await reload()
      })}>Confirm removal</button>
    </div>}
  </section>
}
