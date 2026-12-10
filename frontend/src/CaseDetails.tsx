import { useState } from 'react'
import { FolderKanban } from 'lucide-react'
import { type CaseDetail, type Controls } from './controls'
import { dateTime, EvidenceImage, label, timeRange } from './Workspace'

const date = (value?: string | null) => value ? dateTime(value) + ' KST' : '—'

export function CaseDetails({ client, detail, title, siteName }: {
  client: Controls; detail: CaseDetail; title?: string; siteName?: string
}) {
  const [photoOpen, setPhotoOpen] = useState(false)
  const rows: [string, string][] = [
    ...(title ? [['Title', title] as [string, string]] : []),
    ['Case ID', detail.case_id],
    ['Site and version', (siteName ?? detail.site_id) + ' · ' + detail.site_version],
    ['Profile', label(detail.profile)],
    ['Last-known location', detail.last_known.camera_id ?? detail.last_known.zone_id ?? 'Unknown'],
    ['Last seen', date(detail.last_known.time)],
    ['Search period', timeRange(detail.window.start, detail.window.end) + ' KST'],
    ['Created', date(detail.created_at)],
    ...(detail.closed_at ? [['Closed', date(detail.closed_at)] as [string, string]] : []),
    ...(detail.retention_due_at ? [['Scheduled retention deadline', date(detail.retention_due_at)] as [string, string]] : []),
  ]
  return <section className="panel case-details" aria-labelledby="details-title">
    <header className="panel-head"><div><h2 id="details-title">Case details</h2><p>Reference photo and reported information</p></div><FolderKanban size={18}/></header>
    <div className="case-detail-body">
      <dl className="candidate-details">{rows.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
      {detail.reference_preview_url && <details className="case-reference" onToggle={(event) => setPhotoOpen(event.currentTarget.open)}>
        <summary>Reference photo</summary>
        {photoOpen && <figure>
          <EvidenceImage client={client} path={detail.reference_preview_url} alt="Reference photo for this case"/>
          <figcaption>Loaded on request</figcaption>
        </figure>}
      </details>}
    </div>
  </section>
}
