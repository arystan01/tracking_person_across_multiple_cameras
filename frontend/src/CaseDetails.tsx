import { FolderKanban } from 'lucide-react'
import { type CaseDetail, type Controls } from './controls'
import { dateTime, EvidenceImage, label, timeRange } from './Workspace'

export function CaseDetails({ client, detail, title }: { client: Controls; detail: CaseDetail; title: string }) {
  const rows: [string, string][] = [
    ['Title', title], ['Case ID', detail.case_id], ['Profile', label(detail.profile)],
    ['Last-known location', detail.last_known.camera_id ?? detail.last_known.zone_id ?? 'Unknown'],
    ['Last seen', dateTime(detail.last_known.time) + ' KST'],
    ['Search period', timeRange(detail.window.start, detail.window.end) + ' KST'],
    ['Created', dateTime(detail.created_at) + ' KST'],
  ]
  return <section className="panel case-details" aria-labelledby="details-title">
    <header className="panel-head"><div><h2 id="details-title">Case details</h2><p>Reference photo and reported information</p></div><FolderKanban size={18}/></header>
    <div>
      <EvidenceImage client={client} path={detail.reference_preview_url} alt="Reference photo of the missing person"/>
      <dl className="candidate-details">{rows.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    </div>
  </section>
}
