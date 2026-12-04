import { useEffect, useRef, useState } from 'react'
import { Printer } from 'lucide-react'
import { type CaseDetail, type CaseView, type Controls, type DecisionRecord, type RouteMap } from './controls'
import { mapRoute, routeBounds } from './routeMap'
import { dateTime, EvidenceImage, label, MapLegend, Modal, timeRange, useMedia, useReadableMap } from './Workspace'

const MAP_WIDTH = 680

function ReportMap({ view, client, map }: { view: CaseView; client: Controls; map: RouteMap }) {
  const media = useMedia(client, map.url, 'image/svg+xml')
  const route = mapRoute(view.best_hypothesis, map.floor_id)
  const area = routeBounds(route, map.width ?? 1200, map.height ?? 800)
  const src = useReadableMap(media.blob, media.src, area.width / MAP_WIDTH, route, area)
  return <figure className="report-map">
    {src ? <img src={src} alt={map.alt_text}/> : <span data-loading={media.error ? undefined : true}>{media.error ?? 'Loading map…'}</span>}
    <figcaption>Floor: {map.floor_id}. White lines show the order of sightings, not the exact path walked.</figcaption>
  </figure>
}

export function CaseReport({ client, view, detail, target, canReadDecisions, notes, setNotes, close }: {
  client: Controls; view: CaseView; detail?: CaseDetail; target?: string; canReadDecisions: boolean; notes: string; setNotes: (notes: string) => void; close: () => void
}) {
  // A report is a snapshot, so later polling must not change it while it is being read or printed.
  const [snapshot] = useState(() => ({ view, detail, generated: new Date().toISOString() }))
  const [decisions, setDecisions] = useState<DecisionRecord[]>()
  const [decisionError, setDecisionError] = useState('')
  const [printing, setPrinting] = useState(false)
  const page = useRef<HTMLElement>(null)
  useEffect(() => {
    if (!canReadDecisions) return
    const abort = new AbortController()
    client.decisions(view.case_id, abort.signal).then(setDecisions).catch((error: unknown) => {
      if (!abort.signal.aborted) setDecisionError(error instanceof Error ? error.message : 'Decisions are unavailable.')
    })
    return () => abort.abort()
  }, [client, view.case_id, canReadDecisions])

  async function print() {
    setPrinting(true)
    // Wait for photos and maps so they are not missing from the PDF.
    for (let wait = 0; wait < 50 && page.current?.querySelector('[data-loading]'); wait++) {
      await new Promise((resolve) => window.setTimeout(resolve, 200))
    }
    await Promise.allSettled([...page.current?.querySelectorAll('img') ?? []].map((image) => image.decode()))
    const title = document.title
    document.title = 'Case report ' + view.case_id
    window.print()
    document.title = title
    setPrinting(false)
  }

  const { view: current, detail: info, generated } = snapshot
  const visits = current.best_hypothesis?.visits ?? []
  const floors = current.rendered_route_maps.filter((map) => mapRoute(current.best_hypothesis, map.floor_id).steps.length)
  const waiting = canReadDecisions && !decisions && !decisionError
  const place = info?.last_known.camera_id ?? info?.last_known.zone_id ?? 'Unknown'
  return <Modal title="Case report" className="report-dialog" close={close}>
    <div className="report-actions">
      <p className="muted">Choose “Save as PDF” in the print window to keep a copy.</p>
      <button className="primary" disabled={printing || waiting} onClick={() => void print()}><Printer size={16}/> {printing ? 'Preparing…' : 'Print or save as PDF'}</button>
    </div>
    <label className="report-notes">Notes for this report<textarea rows={3} maxLength={4000} value={notes} onChange={(event) => setNotes(event.target.value)}/>
      <small className="muted">Printed in the report only. Notes are not saved to the case and are lost when you reload the page.</small></label>
    <article className="case-report" ref={page}>
      <header>
        <div><h1>Case report</h1><p>{target ?? current.case_id}</p>
          <p>Generated {dateTime(generated)} KST. This is a snapshot of the case at that time.</p></div>
        <figure><EvidenceImage client={client} path={info?.reference_preview_url} alt="Reference photo of the missing person"/><figcaption>Reference photo</figcaption></figure>
      </header>
      <section><h2>Case summary</h2><dl>
        <div><dt>Case ID</dt><dd>{current.case_id}</dd></div>
        <div><dt>Status</dt><dd>{label(current.lifecycle)}{current.stop_reason && ' · ' + label(current.stop_reason)}</dd></div>
        {info && <>
          <div><dt>Profile</dt><dd>{label(info.profile)}</dd></div>
          <div><dt>Site</dt><dd>{info.site_id}</dd></div>
          <div><dt>Last known</dt><dd>{place}, {dateTime(info.last_known.time)} KST</dd></div>
          <div><dt>Search period</dt><dd>{timeRange(info.window.start, info.window.end)} KST</dd></div>
          <div><dt>Created</dt><dd>{dateTime(info.created_at)} KST</dd></div>
        </>}
        <div><dt>Last observed</dt><dd>{current.estimate?.last_observed_camera
          ? current.estimate.last_observed_camera + ', ' + dateTime(current.estimate.last_observed_time) + ' KST' : 'No accepted sighting'}</dd></div>
      </dl></section>
      {notes.trim() && <section><h2>Notes</h2><p className="report-note-text">{notes.trim()}</p></section>}
      {floors.length > 0 && <section><h2>Route map</h2>
        <MapLegend layers={current.route_presentation?.shown_layers ?? []}/>
        {floors.map((map) => <ReportMap key={map.floor_id} view={current} client={client} map={map}/>)}
      </section>}
      <section><h2>Route sightings</h2>
        {!visits.length ? <p>No sightings recorded.</p> : <table>
          <thead><tr><th>No.</th><th>Photo</th><th>Camera</th><th>Time (KST)</th><th>Review</th></tr></thead>
          <tbody>{visits.map((visit, index) => {
            const sightings = current.candidates.filter((item) => visit.tracklet_ids?.includes(item.tracklet_id))
            return <tr key={visit.visit_id ?? visit.id ?? index}>
              <td><strong>{index + 1}</strong></td>
              <td>{sightings[0]?.thumbnail_refs?.length ? <EvidenceImage client={client} path={sightings[0].thumbnail_refs[0]} alt={'Sighting ' + (index + 1)}/> : '—'}</td>
              <td>{visit.camera_id ?? visit.camera ?? 'Unknown'}</td>
              <td>{timeRange(visit.t_in, visit.t_out)}</td>
              <td>{visit.source === 'LAST_KNOWN' ? 'Reported last known' : sightings.map((item) => label(item.decision_state)).join(', ') || 'Not available'}
                {(visit.long_gap || visit.flags?.includes('LONG_GAP')) && ' · Long gap before this sighting'}</td>
            </tr>
          })}</tbody></table>}
      </section>
      <section><h2>Operator decisions</h2>
        {!canReadDecisions ? <p>Your account cannot read decisions.</p> : decisionError ? <p>{decisionError}</p>
        : !decisions ? <p>Loading decisions…</p> : !decisions.length ? <p>No decisions recorded.</p> : <table>
          <thead><tr><th>Time (KST)</th><th>Decision</th><th>Candidate</th></tr></thead>
          <tbody>{decisions.map((item) => {
            const candidate = current.candidates.find(({ candidate_id }) => candidate_id === item.candidate_id)
            return <tr key={item.decision_id}><td>{dateTime(item.occurred_at)}</td>
              <td>{item.decision === 'CONFIRM' ? 'Confirmed' : 'Rejected'}{!item.active && ' (revoked)'}</td>
              <td>{candidate?.camera_id && candidate.camera_id + ', ' + dateTime(candidate.t_start) + ' · '}{item.candidate_id}</td></tr>
          })}</tbody></table>}
      </section>
      <section><h2>Coverage issues</h2>
        {!current.unobserved_windows.length && !current.errors.length ? <p>None reported.</p> : <ul>
          {current.errors.map((item, index) => <li key={'error-' + index}>{item.camera_id && item.camera_id + ': '}{item.message ?? item.error ?? label(item.code)}</li>)}
          {current.unobserved_windows.map((gap, index) => <li key={'gap-' + index}>{gap.camera_id ?? 'Unknown camera'}: {gap.reason ?? 'not observed'}
            {gap.t_from && ', ' + (gap.t_to === 'OPEN' ? dateTime(gap.t_from) + ' KST onward' : timeRange(gap.t_from, gap.t_to) + ' KST')}</li>)}
        </ul>}
      </section>
      <footer>Sightings are suggested by appearance and reviewed by operators. They are not proof of identity. This report contains personal data.</footer>
    </article>
  </Modal>
}
