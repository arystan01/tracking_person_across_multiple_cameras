import { useEffect, useState } from 'react'
import { Download, FileClock } from 'lucide-react'
import { type AuditExport, type Controls } from './controls'
import { dateTime } from './Workspace'

export function Audit({ client, refresh }: { client: Controls; refresh: number }) {
  const [events, setEvents] = useState<Record<string, unknown>[]>([])
  const [manifest, setManifest] = useState<AuditExport>()
  const [readError, setReadError] = useState('')
  const [exportError, setExportError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    const abort = new AbortController()
    client.iamAudit(abort.signal).then((next) => {
      if (!abort.signal.aborted) {
        setEvents(next)
        setReadError('')
      }
    }).catch((failure: unknown) => {
      if (!abort.signal.aborted) setReadError(failure instanceof Error ? failure.message : 'Audit is unavailable.')
    })
    return () => abort.abort()
  }, [client, refresh])
  return <>
    <div className="page-head"><div><h1>Security audit</h1><p>Permanent IAM audit and signed case audit exports.</p></div>
      <button className="primary" disabled={busy} onClick={async () => {
        setBusy(true); setExportError('')
        try { setManifest(await client.createAuditExport()) }
        catch (failure) { setExportError(failure instanceof Error ? failure.message : 'Export failed.') }
        finally { setBusy(false) }
      }}><FileClock size={16}/>{busy ? 'Preparing…' : 'Create audit export'}</button></div>
    {exportError && <p className="notice error" role="alert">{exportError}</p>}
    {manifest && <section className="panel"><h2>Audit export ready</h2><p>{manifest.row_count} events · SHA-256 {manifest.sha256}</p>
      <div className="dialog-actions"><a className="secondary" href={'/dashboard-api/controls' + manifest.events_url}><Download size={15}/> Events</a><a className="secondary" href={'/dashboard-api/controls' + manifest.manifest_url}><Download size={15}/> Manifest</a></div></section>}
    <section className="panel cases-panel"><h2>IAM events</h2>
      {readError && <p className="notice error" role="alert">{readError}</p>}
      {events.map((event, index) => <div className="case-row" key={String(event.event_id ?? index)}><FileClock size={18}/><span><strong>{String(event.event_type ?? 'Event')}</strong><small>{typeof event.occurred_at === 'string' ? dateTime(event.occurred_at) + ' KST' : 'Time unavailable'}</small></span></div>)}
      {!readError && !events.length && <p className="muted">No IAM events.</p>}
    </section>
  </>
}
