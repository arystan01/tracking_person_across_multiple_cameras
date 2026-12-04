import { useEffect, useState, type FormEvent } from 'react'
import { CalendarClock, Gavel, History, LockKeyhole, UnlockKeyhole } from 'lucide-react'
import { type CaseDetail, type CaseView, type Controls, type DecisionRecord, type LegalHold } from './controls'
import { dateTime, label } from './Workspace'

const message = (error: unknown) => error instanceof Error ? error.message : 'The action could not be completed.'

function retentionSummary(lifecycle: string, due: string | null | undefined, activeHolds: number) {
  if (lifecycle === 'DELETED') return 'Case content has been deleted. Audit records are kept.'
  if (activeHolds > 0) return 'Deletion is paused by ' + activeHolds + ' active legal hold' + (activeHolds === 1 ? '' : 's') + '.' +
    (due ? ' The retention period ends ' + dateTime(due) + ' KST.' : '')
  if (lifecycle === 'DELETE_REQUESTED') return 'Deletion has been requested and is in progress.'
  if (due) return 'Case data is scheduled for deletion on ' + dateTime(due) + ' KST, unless a legal hold is set.'
  if (['PREPARING', 'SEARCHING'].includes(lifecycle)) return 'The retention period starts when the search closes. The deletion date will appear here.'
  return 'No deletion date is available for this case.'
}

export function CaseGovernance({ client, view, detail, canReview, canLegalHold, onView, refresh, refreshKey = 0 }: {
  client: Controls; view: CaseView; detail?: CaseDetail; canReview: boolean; canLegalHold: boolean
  onView: (view: CaseView) => void; refresh: () => void; refreshKey?: number
}) {
  const [decisions, setDecisions] = useState<DecisionRecord[]>([])
  const [events, setEvents] = useState<Record<string, unknown>[]>([])
  const [holds, setHolds] = useState<LegalHold[]>([])
  const [loadErrors, setLoadErrors] = useState<string[]>([])
  const [actionError, setActionError] = useState('')
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [releasing, setReleasing] = useState<string>()
  const [cycle, setCycle] = useState(0)

  useEffect(() => {
    const abort = new AbortController()
    setLoading(true)
    Promise.allSettled([
      canReview ? client.decisions(view.case_id, abort.signal) : Promise.resolve([]),
      client.events(view.case_id, abort.signal),
      canLegalHold ? client.legalHolds(view.case_id, abort.signal) : Promise.resolve([]),
    ]).then(([nextDecisions, nextEvents, nextHolds]) => {
      if (!abort.signal.aborted) {
        const failures: string[] = []
        if (nextDecisions.status === 'fulfilled') setDecisions(nextDecisions.value)
        else failures.push('Decision history: ' + message(nextDecisions.reason))
        if (nextEvents.status === 'fulfilled') setEvents(nextEvents.value)
        else failures.push('Case events: ' + message(nextEvents.reason))
        if (nextHolds.status === 'fulfilled') setHolds(nextHolds.value)
        else failures.push('Legal holds: ' + message(nextHolds.reason))
        setLoadErrors(failures)
        setLoading(false)
      }
    })
    return () => abort.abort()
  }, [client, view.case_id, view.revision, canReview, canLegalHold, cycle, refreshKey])

  async function revoke(record: DecisionRecord, form: HTMLFormElement) {
    const reason = String(new FormData(form).get('reason') ?? '').trim()
    if (!reason || busy) return
    setBusy(true); setActionError('')
    try {
      onView(await client.revoke(view.case_id, record, reason, view.revision))
      form.reset(); setCycle((value) => value + 1); refresh()
    } catch (failure) { setActionError(message(failure)) }
    finally { setBusy(false) }
  }

  async function setHold(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (busy) return
    const form = event.currentTarget; const fields = new FormData(form)
    setBusy(true); setActionError('')
    try {
      await client.setLegalHold(view.case_id, String(fields.get('ticket')).trim(), String(fields.get('reason')).trim(), view.revision)
      form.reset(); setCycle((value) => value + 1); refresh()
    } catch (failure) { setActionError(message(failure)) }
    finally { setBusy(false) }
  }

  async function releaseHold(event: FormEvent<HTMLFormElement>, hold: LegalHold) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    const ticket = String(fields.get('release_ticket')).trim()
    const reason = String(fields.get('release_reason')).trim()
    if (!ticket || !reason || busy) return
    setBusy(true); setActionError('')
    try {
      await client.releaseLegalHold(view.case_id, hold, ticket, reason, view.revision)
      setReleasing(undefined); setCycle((value) => value + 1); refresh()
    } catch (failure) { setActionError(message(failure)) }
    finally { setBusy(false) }
  }

  return <section className="panel governance" aria-labelledby="governance-title">
    <header className="panel-head"><div><h2 id="governance-title">Review history and governance</h2><p>Immutable operator decisions, case events and preservation controls.</p></div><Gavel size={18}/></header>
    <p className="retention-summary"><CalendarClock size={17} aria-hidden="true"/><span><strong>Data retention</strong>
      {retentionSummary(view.lifecycle, detail?.retention_due_at, holds.filter((item) => item.active).length)}</span></p>
    {loadErrors.length > 0 && <div className="notice error" role="alert">
      {loadErrors.map((error) => <p key={error}>{error}</p>)}
      <button className="secondary" disabled={loading} onClick={() => setCycle((value) => value + 1)}>
        {loading ? 'Reloading history…' : 'Reload history'}
      </button>
    </div>}
    {actionError && <p className="notice error" role="alert">{actionError}</p>}
    {canReview && <details open><summary><History size={15}/> Decision history ({decisions.length})</summary>
      {decisions.length === 0 ? <p className="muted">No operator decisions recorded.</p> : <ul className="governance-list">{decisions.map((record) => <li key={record.decision_id}>
        <span><strong>{label(record.decision)}</strong> · {record.candidate_id}<small>{dateTime(record.occurred_at)} KST · {record.active ? 'Active' : 'Revoked'}</small></span>
        {record.active && <form onSubmit={(event) => { event.preventDefault(); void revoke(record, event.currentTarget) }}>
          <input name="reason" required maxLength={1000} placeholder="Reason for revoke" aria-label={'Revoke reason for ' + record.decision_id}/>
          <button className="secondary" disabled={busy}>Revoke</button>
        </form>}
      </li>)}</ul>}
    </details>}
    {canLegalHold && <details><summary><LockKeyhole size={15}/> Legal holds ({holds.filter((item) => item.active).length} active)</summary>
      <form className="hold-form" onSubmit={setHold}>
        <input name="ticket" required maxLength={256} placeholder="External ticket ID"/>
        <input name="reason" required maxLength={1000} placeholder="Preservation reason"/>
        <button className="secondary" disabled={busy}><LockKeyhole size={14}/> Set legal hold</button>
      </form>
      <ul className="governance-list">{holds.map((hold) => <li key={hold.hold_id}><span><strong>{hold.external_ticket_id}</strong><small>{hold.reason} · {hold.active ? 'Active' : 'Released'}</small></span>
        {hold.active && (releasing === hold.hold_id
          ? <form onSubmit={(event) => void releaseHold(event, hold)}>
            <input name="release_ticket" required maxLength={256} placeholder="Release ticket ID" aria-label={'Release ticket for ' + hold.external_ticket_id} autoFocus/>
            <input name="release_reason" required maxLength={1000} placeholder="Reason for release" aria-label={'Release reason for ' + hold.external_ticket_id}/>
            <button type="button" className="secondary" disabled={busy} onClick={() => setReleasing(undefined)}>Cancel</button>
            <button className="primary" disabled={busy}>Release hold</button>
          </form>
          : <button className="secondary" disabled={busy} onClick={() => setReleasing(hold.hold_id)}><UnlockKeyhole size={14}/> Release</button>)}</li>)}</ul>
    </details>}
    <details><summary><History size={15}/> Case events ({events.length})</summary>
      <ol className="event-list">{events.slice().reverse().map((event, index) => <li key={String(event.event_id ?? index)}><strong>{label(String(event.event_type ?? 'event'))}</strong><span>{dateTime(String(event.occurred_at ?? ''))} KST</span></li>)}</ol>
    </details>
  </section>
}
