import { useState } from 'react'
import { type CaseDetail, type Controls } from './controls'
import { dateTime, EvidenceImage, label } from './Workspace'

const date = (value?: string | null) => value ? dateTime(value) + ' KST' : '—'

export function CaseDetails({ detail, client, siteName }: {
  detail: CaseDetail; client: Controls; siteName?: string
}) {
  const [expanded, setExpanded] = useState(false)
  const location = detail.last_known.camera_id ?? detail.last_known.zone_id
  return <details className="panel case-details" onToggle={(event) => setExpanded(event.currentTarget.open)}>
    <summary>Case details</summary>
    {expanded && <div className="case-detail-body">
      <dl className="candidate-details">
        <div><dt>Site and version</dt><dd>{siteName ?? detail.site_id} · {detail.site_version}</dd></div>
        <div><dt>Profile</dt><dd>{label(detail.profile)}</dd></div>
        <div><dt>Reported last known</dt><dd>{location ?? 'Unknown location'} · {date(detail.last_known.time)}</dd></div>
        <div><dt>Search window</dt><dd>{date(detail.window.start)} – {date(detail.window.end)}</dd></div>
        <div><dt>Created</dt><dd>{date(detail.created_at)}</dd></div>
        {detail.closed_at && <div><dt>Closed</dt><dd>{date(detail.closed_at)}</dd></div>}
        {detail.retention_due_at && <div><dt>Scheduled retention deadline</dt><dd>{date(detail.retention_due_at)}</dd></div>}
      </dl>
      {detail.reference_preview_url && <figure>
        <EvidenceImage client={client} path={detail.reference_preview_url} alt="Reference photo for this case"/>
        <figcaption>Reference photo</figcaption>
      </figure>}
    </div>}
  </details>
}
