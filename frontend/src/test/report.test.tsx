import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { CaseReport } from '../CaseReport'
import { Controls, withSavedCandidates, type CaseView } from '../controls'
import { Workspace } from '../Workspace'

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

const saved: CaseView = {
  case_id: 'c', revision: 1, route_revision: 1, lifecycle: 'SAVED', done: true, candidates: [], rendered_route_maps: [],
  search_progress: {}, errors: [], unobserved_windows: [], watch: [],
  best_hypothesis: { visits: [
    { t_in: '2026-01-01T01:00:00Z', camera_id: 'Cam001', source: 'LAST_KNOWN', tracklet_ids: [] },
    { t_in: '2026-01-01T01:00:10Z', t_out: '2026-01-01T01:00:12Z', camera_id: 'Cam002', tracklet_ids: ['t1'], appearance_score: .9 },
  ] },
  clips: [
    { clip_id: 'clip', candidate_id: 'cand', tracklet_id: 't1', camera_id: 'Cam002', status: 'READY', state: 'CONFIRMED', t_start: '2026-01-01T01:00:08Z', url: '/v1/cases/c/clips/clip' },
    { clip_id: 'other', candidate_id: 'no', tracklet_id: 't2', camera_id: 'Cam002', status: 'READY', state: 'HOLD' },
  ],
}

it('keeps confirmed sightings openable after the case is saved', () => {
  const view = withSavedCandidates(saved)
  expect(view.candidates).toHaveLength(1)
  expect(view.candidates[0]).toMatchObject({
    candidate_id: 'cand', decision_state: 'CONFIRMED', t_start: '2026-01-01T01:00:10Z', appearance_score: .9,
    thumbnail_refs: ['/v1/cases/c/candidates/cand/thumbnails/0'],
  })
  const onPick = vi.fn()
  render(<Workspace cycle={0} view={view} onPick={onPick}/>)
  fireEvent.click(screen.getByRole('button', { name: /Open sighting · Confirmed, Cam002, route step 2/ }))
  expect(onPick).toHaveBeenCalledWith(view.candidates[0])
  // Other states already list their own candidates.
  expect(withSavedCandidates({ ...saved, lifecycle: 'CLOSED' }).candidates).toEqual([])
})

it('reports sightings and decisions, then opens the print window', async () => {
  const client = new Controls()
  vi.spyOn(client, 'media').mockRejectedValue(new Error('Image unavailable'))
  vi.spyOn(client, 'decisions').mockResolvedValue([
    { decision_id: 'd1', candidate_id: 'cand', tracklet_id: 't1', decision: 'CONFIRM', occurred_at: '2026-01-01T02:00:00Z', active: true },
    { decision_id: 'd2', candidate_id: 'no', tracklet_id: 't2', decision: 'REJECT', occurred_at: '2026-01-01T02:01:00Z', active: false },
  ])
  const print = vi.spyOn(window, 'print').mockImplementation(() => {})
  render(<CaseReport client={client} view={withSavedCandidates(saved)} target="Person" canReadDecisions notes="Wearing a hat" setNotes={() => {}} close={() => {}}/>)
  expect(await screen.findByText('Rejected (revoked)')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Notes' }).parentElement).toHaveTextContent('Wearing a hat')
  const [sightings] = screen.getAllByRole('table')
  expect(within(sightings).getAllByRole('row')).toHaveLength(3)
  expect(sightings).toHaveTextContent('Reported last known')
  fireEvent.click(screen.getByRole('button', { name: 'Print or save as PDF' }))
  await waitFor(() => expect(print).toHaveBeenCalledOnce())
})
