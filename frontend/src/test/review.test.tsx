import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { CandidateDialog, candidateSignals, ReviewQueue, timeRange, Workspace } from '../Workspace'
import { Controls, type Candidate, type CaseView } from '../controls'

beforeAll(() => {
  // jsdom has no modal dialog implementation.
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

const candidate: Candidate = {
  candidate_id: 'candidate-1', tracklet_id: 'tracklet-1', camera_id: 'Cam002', appearance_score: 0.8123,
  t_start: '2026-01-01T14:59:50Z', t_end: '2026-01-01T15:00:10Z', decision_state: 'UNREVIEWED', clip_state: 'HOLD',
  thumbnail_refs: ['/v1/cases/c/candidates/candidate-1/thumbnails/0', '/v1/cases/c/candidates/candidate-1/thumbnails/1'],
}
function caseView(overrides: Partial<CaseView> = {}): CaseView {
  return {
    case_id: 'c', revision: 1, route_revision: 1, lifecycle: 'CLOSED', done: true, candidates: [candidate],
    rendered_route_maps: [], search_progress: {}, errors: [], unobserved_windows: [], watch: [], ...overrides,
  }
}
const gapRoute = { id: 'alt', requires_confirmation: true, visits: [
  { id: 'v1', camera_id: 'Cam002', t_in: candidate.t_start!, tracklet_ids: ['tracklet-1'], long_gap: true },
] }
function mediaClient() {
  const BrowserURL = URL
  let count = 0
  vi.stubGlobal('URL', class extends BrowserURL {
    static createObjectURL = () => 'blob:' + ++count
    static revokeObjectURL = vi.fn()
  })
  const client = new Controls()
  return { client, media: vi.spyOn(client, 'media').mockResolvedValue(new Blob(['x'], { type: 'image/jpeg' })) }
}

it('repeats the date in a range only when it crosses midnight in KST', () => {
  expect(timeRange('2026-01-01T14:59:50Z', '2026-01-01T15:00:10Z')).toBe('1 Jan 2026, 23:59:50 – 2 Jan 2026, 00:00:10')
  expect(timeRange('2026-01-01T01:00:00Z', '2026-01-01T01:00:10Z')).toBe('1 Jan 2026, 10:00:00 – 10:00:10')
  expect(timeRange('2026-01-01T01:00:00Z', null)).toBe('1 Jan 2026, 10:00:00')
})

it('derives long-gap signals from route visits, not unrelated sightings', () => {
  const view = { alternatives: [gapRoute] }
  expect(candidateSignals(view, candidate)).toEqual({ longGap: true, needsConfirmation: true })
  expect(candidateSignals(view, { ...candidate, decision_state: 'CONFIRMED' })).toEqual({ longGap: true, needsConfirmation: false })
  expect(candidateSignals(view, { ...candidate, tracklet_id: 'other' })).toEqual({ longGap: false, needsConfirmation: false })
})

it('shows thumbnails, warnings and clip state in the review queue', async () => {
  const { client, media } = mediaClient()
  const onPick = vi.fn()
  render(<ReviewQueue view={caseView({ alternatives: [gapRoute] })} client={client} onPick={onPick}/>)
  const row = screen.getByRole('button', { name: /Cam002/ })
  expect(row).toHaveTextContent('Needs confirmation')
  expect(row).toHaveTextContent('Long gap')
  expect(row).toHaveTextContent('Clip on temporary hold')
  await waitFor(() => expect(row.querySelector('img')).not.toBeNull())
  expect(media).toHaveBeenCalledOnce()
  fireEvent.click(row)
  expect(onPick).toHaveBeenCalledWith(candidate)
})

it('compares the reference photo with each candidate crop', async () => {
  const { client, media } = mediaClient()
  render(<CandidateDialog candidate={candidate} view={{ alternatives: [gapRoute] }} reference="/v1/cases/c/reference"
    client={client} close={vi.fn()} submit={vi.fn()} canReview busy={false}/>)
  expect(await screen.findByAltText('Reference photo of the missing person')).toBeInTheDocument()
  expect(await screen.findByAltText('Candidate crop 1')).toBeInTheDocument()
  expect(media).toHaveBeenCalledWith('/v1/cases/c/reference', 'image/*', expect.any(AbortSignal))
  fireEvent.click(screen.getByRole('button', { name: 'Show crop 2' }))
  expect(await screen.findByAltText('Candidate crop 2')).toBeInTheDocument()
  expect(screen.getByText(/until an operator confirms it/)).toBeInTheDocument()
})

it('shows the location estimate without presenting fallback ranges as measurements', () => {
  const estimate = {
    last_observed_camera: 'Cam002', last_observed_time: '2026-01-01T01:00:00Z',
    speed_range: { minimum: 0, maximum: 2.5, unit: 'm/s', source: 'FALLBACK' },
    distance_range: { minimum: 18.2, maximum: 24.9, unit: 'm', source: 'MIXED' },
  } as const
  render(<Workspace view={caseView({ estimate, route_presentation: { position_state: 'LOST', shown_layers: ['SEARCH_AREA'] } })} cycle={0}/>)
  const card = within(screen.getByRole('region', { name: 'Location estimate' }))
  expect(card.getByText('Out of camera coverage')).toBeInTheDocument()
  expect(card.getByText('Not enough observations')).toBeInTheDocument()
  expect(card.queryByText(/2\.5/)).not.toBeInTheDocument()
  expect(card.getByText('18–25 m · observed and inferred')).toBeInTheDocument()
})

it('opens the matching candidate from a route sighting', () => {
  const onPick = vi.fn()
  render(<Workspace cycle={0} onPick={onPick} view={caseView({ best_hypothesis: { visits: [
    { id: 'v0', camera_id: 'Cam001', t_in: '2026-01-01T14:50:00Z', source: 'LAST_KNOWN' },
    { id: 'v1', camera_id: 'Cam002', t_in: candidate.t_start!, t_out: candidate.t_end, tracklet_ids: ['tracklet-1'] },
  ] } })}/>)
  expect(screen.getByText(/Reported last known/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Open sighting · Unreviewed, Cam002, route step 2' }))
  expect(onPick).toHaveBeenCalledWith(candidate)
})

it('lists only the map layers Routing has drawn', async () => {
  const { client } = mediaClient()
  render(<Workspace cycle={0} client={client} view={caseView({
    rendered_route_maps: [{ floor_id: 'F1', url: '/v1/cases/c/routes/1/F1.svg', alt_text: 'Route' }],
    route_presentation: { position_state: 'LAST_SEEN', shown_layers: ['LAST_POSITION', 'OBSERVED'] },
  })}/>)
  const legend = await screen.findByRole('list', { name: 'Map legend' })
  expect(within(legend).getAllByRole('listitem').map((item) => item.textContent)).toEqual(['1Sightings in order', 'Last confirmed'])
})

it('remembers whether the estimated route is shown when switching views', async () => {
  const { client } = mediaClient()
  render(<Workspace cycle={0} client={client} view={caseView({
    rendered_route_maps: [{ floor_id: 'F1', url: '/v1/cases/c/routes/1/F1.svg', alt_text: 'Route' }],
    route_presentation: { position_state: 'LAST_SEEN', shown_layers: ['INFERRED'] },
  })}/>)
  const toggle = () => screen.findByRole('button', { name: 'Estimated walkway route' })
  expect(await toggle()).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(await toggle())
  fireEvent.click(screen.getByRole('button', { name: 'Merged video' }))
  fireEvent.click(screen.getByRole('button', { name: 'Route map' }))
  expect(await toggle()).toHaveAttribute('aria-pressed', 'false')
})
