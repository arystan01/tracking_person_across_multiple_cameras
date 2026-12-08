import { useState } from 'react'
import { ArrowUpRight, FolderKanban, Search } from 'lucide-react'
import { type CaseSummary, type SiteCatalog } from './controls'
import { dateTime, label } from './Workspace'

const filters = [
  { name: 'All' },
  { name: 'Active', states: ['PREPARING', 'SEARCHING'] },
  { name: 'Closed', states: ['CLOSED', 'EXPORTING'] },
  { name: 'Saved', states: ['SAVED'] },
  { name: 'Failed', states: ['FAILED'] },
  { name: 'Deleted', states: ['DELETE_REQUESTED', 'DELETED'] },
] as { name: string; states?: string[] }[]

// Dashboard-generated target IDs are UUIDs, so show a short case reference instead.
export const caseName = (item: Pick<CaseSummary, 'case_id' | 'target_id'>) => /^target-[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(item.target_id)
  ? 'Case ' + item.case_id.replace(/^case-/, '').slice(0, 8)
  : item.target_id === '__deleted__' ? 'Deleted case' : item.target_id

export function CaseList({ cases, sites, error, open }: {
  cases: CaseSummary[]; sites: SiteCatalog[]; error: string; open: (id: string) => void
}) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('All')
  const siteName = (item: CaseSummary) => sites.find((site) => site.site_id === item.site_id && site.site_version === item.site_version)?.display_name ?? item.site_id
  const text = query.toLowerCase().trim()
  const matches = cases.filter((item) => [caseName(item), item.case_id, item.target_id, item.site_id, siteName(item), item.lifecycle]
    .some((value) => value.toLowerCase().includes(text)))
  const inFilter = (states?: string[]) => matches.filter((item) => !states || states.includes(item.lifecycle))
  const visible = inFilter(filters.find((item) => item.name === filter)?.states)
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))

  return <section className="panel cases-panel">
    <label className="search"><Search size={17}/><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search cases" aria-label="Search cases"/></label>
    <div className="queue-filters case-filters" role="group" aria-label="Case status filter">
      {filters.map(({ name, states }) => <button key={name} aria-pressed={filter === name} onClick={() => setFilter(name)}>{name} <span>{inFilter(states).length}</span></button>)}
    </div>
    {error && <p className="notice error" role="alert">{error}</p>}
    {visible.map((item) => <button className="case-row" onClick={() => open(item.case_id)} key={item.case_id}><FolderKanban size={20}/>
      <span><strong>{caseName(item)}</strong><small>{siteName(item)} · Created {dateTime(item.created_at)} KST</small><small className="case-id">{item.case_id}</small></span>
      <span className="tag">{label(item.lifecycle)}</span><ArrowUpRight size={17}/></button>)}
    {!visible.length && !error && <p className="muted">No cases match this view.</p>}
  </section>
}
