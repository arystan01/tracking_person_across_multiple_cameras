import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { CandidateDialog, ReviewQueue, Workspace } from '../Workspace'
import { CaseDetails } from '../CaseDetails'
import { SearchStages } from '../SearchStages'
import { Controls, type CaseView } from '../controls'

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('shows a review suggestion without treating it as a decision', () => {
  render(<ReviewQueue view={{ candidates: [{
    candidate_id: 'candidate', tracklet_id: 'tracklet', camera_id: 'Cam003',
    decision_state: 'UNREVIEWED', flags: ['EARLY_REVIEW'],
  }] }} onPick={vi.fn()}/>)
  expect(screen.getByRole('button', { name: /Cam003.*Review suggested/ })).toBeInTheDocument()
  expect(screen.getByText('1 awaiting review')).toBeInTheDocument()
})

function closedCase(overrides: Partial<CaseView> = {}): CaseView {
  return {
    case_id: 'closed', revision: 4, route_revision: 3, lifecycle: 'CLOSED',
    done: true, candidates: [], rendered_route_maps: [], search_progress: {},
    errors: [], unobserved_windows: [], watch: [],
    clips: [{ clip_id: 'clip-1', state: 'CONFIRMED', status: 'READY', url: '/v1/cases/closed/clips/clip-1' }],
    ...overrides,
  }
}

function mediaClient() {
  const BrowserURL = URL
  const create = vi.fn(() => 'blob:merged-video')
  const revoke = vi.fn()
  vi.stubGlobal('URL', class extends BrowserURL {
    static createObjectURL = create
    static revokeObjectURL = revoke
  })
  const client = new Controls()
  const media = vi.spyOn(client, 'media').mockResolvedValue(new Blob(['video'], { type: 'video/mp4' }))
  return { client, media, create, revoke }
}

it('shows versioned case details and loads the reference only when expanded', async () => {
  const { client, media, revoke } = mediaClient()
  media.mockResolvedValue(new Blob(['reference'], { type: 'image/jpeg' }))
  const path = '/v1/cases/closed/reference'
  const { container } = render(<CaseDetails client={client} siteName="NVIDIA Warehouse · 4 cameras" detail={{
    case_id: 'closed', target_id: 'target', lifecycle: 'CLOSED', revision: 4, route_revision: 3,
    created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:01:00Z',
    site_id: 'nvidia-mtmc-4cam', site_version: 'nvidia-4cam-v1', params_version: 'v3', profile: 'ADULT',
    last_known: { camera_id: 'Cam004', time: '2026-01-01T00:00:00Z' },
    window: { start: '2026-01-01T00:00:00Z', end: '2026-01-01T00:01:00Z' },
    retention_due_at: '2026-01-02T00:00:00Z', reference_preview_url: path,
  }}/>)
  expect(media).not.toHaveBeenCalled()
  const details = container.querySelector('details')!
  details.open = true
  fireEvent(details, new Event('toggle'))
  expect(await screen.findByRole('img', { name: 'Reference photo for this case' })).toBeInTheDocument()
  expect(screen.getByText('NVIDIA Warehouse · 4 cameras · nvidia-4cam-v1')).toBeInTheDocument()
  expect(screen.getByText('2 Jan 2026, 09:00:00 KST')).toBeInTheDocument()
  expect(media).toHaveBeenCalledExactlyOnceWith(path, 'image/*', expect.any(AbortSignal))
  details.open = false
  fireEvent(details, new Event('toggle'))
  await waitFor(() => expect(revoke).toHaveBeenCalled())
})

it('warns about a long gap without making or overriding a candidate decision', () => {
  const submit = vi.fn()
  render(<CandidateDialog candidate={{ candidate_id: 'candidate', tracklet_id: 'tracklet',
    decision_state: 'UNREVIEWED', flags: ['LONG_GAP'] }} view={{}} submit={submit} close={vi.fn()} canReview={false} busy={false}/>)
  expect(screen.getByRole('status')).toHaveTextContent('Long gap before this sighting')
  expect(screen.queryByRole('button', { name: 'Confirm match' })).not.toBeInTheDocument()
  expect(submit).not.toHaveBeenCalled()
})

it('opens a closed case on its route and explains missing accepted evidence', () => {
  const view: CaseView = {
    case_id: 'closed', revision: 4, route_revision: 3, lifecycle: 'CLOSED',
    done: true, candidates: [], rendered_route_maps: [], search_progress: {},
    errors: [], unobserved_windows: [], watch: [],
    route_presentation: { position_state: 'UNKNOWN' },
  }
  render(<Workspace view={view} cycle={0}/>)
  expect(screen.getByRole('button', { name: 'Route map' })).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('status')).toHaveTextContent('A floor plan alone does not indicate a tracked route')
  fireEvent.click(screen.getByRole('button', { name: 'Merged video' }))
  expect(screen.getByText('Merged video has not been generated')).toBeInTheDocument()
  expect(screen.queryByText('No camera frame available')).not.toBeInTheDocument()
})

it('opens published evidence by tracklet without guessing a candidate from its camera or time', () => {
  const onPick = vi.fn()
  const time = '2026-01-01T00:00:03Z'
  const evidence = { candidate_id: 'confirmed', tracklet_id: 'observed', camera_id: 'Cam012', t_start: time, decision_state: 'CONFIRMED' as const }
  render(<Workspace view={closedCase({
    best_hypothesis: { visits: [
      { visit_id: 'verified', camera_id: 'Cam012', t_in: time, tracklet_ids: ['observed'] },
      { visit_id: 'unpublished', camera_id: 'Cam012', t_in: time, tracklet_ids: ['private'] },
      { visit_id: 'reported', camera_id: 'Cam012', t_in: time, source: 'LAST_KNOWN' },
    ] },
    candidates: [evidence, { ...evidence, candidate_id: 'different', tracklet_id: 'other' }],
  })} cycle={0} onPick={onPick}/>)
  fireEvent.click(screen.getByText('Route sightings (3)'))
  const links = screen.getAllByRole('button', { name: /^Open sighting/ })
  expect(links).toHaveLength(1)
  fireEvent.click(links[0])
  expect(onPick).toHaveBeenCalledExactlyOnceWith(evidence)
})

it('plays only the confirmed clip linked to a saved sighting by Controls', async () => {
  const { client, media } = mediaClient()
  const clip = { clip_id: 'archived', tracklet_id: 'verified', status: 'READY', state: 'CONFIRMED', url: '/v1/cases/closed/clips/archived', camera_id: 'Cam012' }
  render(<Workspace view={closedCase({
    lifecycle: 'SAVED',
    best_hypothesis: { visits: [{ camera_id: 'Cam012', t_in: '2026-01-01T00:00:03Z', tracklet_ids: ['verified'] }] },
    clips: [clip, { ...clip, clip_id: 'other', tracklet_id: 'other' }, { ...clip, clip_id: 'held', state: 'HOLD' }],
  })} client={client} cycle={0}/>)
  fireEvent.click(screen.getByText('Route sightings (1)'))
  fireEvent.click(screen.getByRole('button', { name: 'Play clip 1 for sighting 1, Cam012' }))
  expect(await screen.findByLabelText('Sighting clip')).toHaveAttribute('src', 'blob:merged-video')
  expect(media).toHaveBeenCalledExactlyOnceWith(clip.url, 'video/mp4', expect.any(AbortSignal))
})

it('replaces live preview with recorded media when the active search closes without auto-export', () => {
  const requestExport = vi.fn()
  const { rerender } = render(<Workspace view={closedCase({ lifecycle: 'SEARCHING', done: false })}
    cycle={0} requestExport={requestExport}/>)
  expect(screen.getByRole('button', { name: 'Live preview' })).toHaveAttribute('aria-pressed', 'true')
  rerender(<Workspace view={closedCase()} cycle={1} requestExport={requestExport}/>)
  expect(screen.queryByText('No camera frame available')).not.toBeInTheDocument()
  expect(screen.queryByText(/published feeds/)).not.toBeInTheDocument()
  expect(requestExport).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Generate merged video' }))
  expect(requestExport).toHaveBeenCalledOnce()
  expect(screen.getByText('Export finalizes the case and ends candidate review.')).toBeInTheDocument()
})

it('plays ready merged MP4 inline, without restarting it on each case poll', async () => {
  const { client, media, revoke } = mediaClient()
  const view = closedCase({ lifecycle: 'SAVED', export: {
    export_request_id: 'export-1', status: 'READY', url: '/v1/cases/closed/export',
  } })
  const { rerender, unmount } = render(<Workspace view={view} client={client} cycle={0}/>)
  fireEvent.click(screen.getByRole('button', { name: 'Merged video' }))
  const video = await screen.findByLabelText('Merged case video')
  expect(video).toHaveAttribute('src', 'blob:merged-video')
  expect(video).toHaveAttribute('controls')
  expect(screen.getByRole('link', { name: 'Download MP4' })).toHaveAttribute('download', 'closed.mp4')
  expect(media).toHaveBeenCalledWith('/v1/cases/closed/export', 'video/mp4', expect.any(AbortSignal))
  rerender(<Workspace view={{ ...view, revision: 5 }} client={client} cycle={1}/>)
  expect(media).toHaveBeenCalledOnce()
  expect(screen.getByLabelText('Merged case video')).toBe(video)
  rerender(<Workspace view={{ ...view, export: { ...view.export, export_request_id: 'export-2' } }} client={client} cycle={2}/>)
  await waitFor(() => expect(media).toHaveBeenCalledTimes(2))
  unmount()
  expect(revoke).toHaveBeenCalledTimes(2)
})

it('shows export processing instead of playing an older ready export', () => {
  const { client, media } = mediaClient()
  render(<Workspace view={closedCase({ lifecycle: 'EXPORTING', export: {
    export_request_id: 'old-export', status: 'READY', url: '/v1/cases/closed/export',
  } })} client={client} cycle={0}/>)
  fireEvent.click(screen.getByRole('button', { name: 'Merged video' }))
  expect(screen.getByRole('status')).toHaveTextContent('Clip worker is assembling')
  expect(screen.queryByLabelText('Merged case video')).not.toBeInTheDocument()
  expect(media).not.toHaveBeenCalled()
  expect(screen.queryByRole('button', { name: 'Generate merged video' })).not.toBeInTheDocument()
})

it('reports a failed export and offers only an explicit authorized retry', () => {
  const requestExport = vi.fn()
  render(<Workspace view={closedCase({ export: { status: 'FAILED', error_code: 'MEDIA_FAILED' } })}
    cycle={0} requestExport={requestExport}/>)
  fireEvent.click(screen.getByRole('button', { name: 'Merged video' }))
  expect(screen.getByRole('alert')).toHaveTextContent('Media failed')
  expect(requestExport).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Retry merged video' }))
  expect(requestExport).toHaveBeenCalledOnce()
})

it('does not offer export to a read-only user or enable it for unready clips', () => {
  const view = closedCase({ clips: [] })
  const { rerender } = render(<Workspace view={view} cycle={0}/>)
  fireEvent.click(screen.getByRole('button', { name: 'Merged video' }))
  expect(screen.queryByRole('button', { name: 'Generate merged video' })).not.toBeInTheDocument()
  rerender(<Workspace view={view} cycle={1} requestExport={vi.fn()}/>)
  expect(screen.getByRole('button', { name: 'Generate merged video' })).toBeDisabled()
  rerender(<Workspace view={closedCase({ clips: [{ clip_id: 'clip-1', state: 'CONFIRMED', status: 'PENDING' }] })}
    cycle={2} requestExport={vi.fn()}/>)
  expect(screen.getByRole('button', { name: 'Generate merged video' })).toBeDisabled()
  expect(screen.getByText('Waiting for all confirmed clips to be ready.')).toBeInTheDocument()
})

it('reports merged media loading failures without showing a fake playable video', async () => {
  const { client, media } = mediaClient()
  media.mockRejectedValue(new Error('Video unavailable.'))
  render(<Workspace view={closedCase({ export: { status: 'READY', url: '/v1/cases/closed/export' } })}
    client={client} cycle={0}/>)
  fireEvent.click(screen.getByRole('button', { name: 'Merged video' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Video unavailable.')
  expect(screen.queryByLabelText('Merged case video')).not.toBeInTheDocument()
})

it('does not present blocked Routing as active video search', () => {
  render(<SearchStages lifecycle="SEARCHING" mode="CATCHING_UP" done={false} processingStatus="BLOCKED"/>)
  expect(screen.getByRole('alert')).toHaveTextContent('Search cannot advance')
  expect(document.querySelector('[aria-current="step"]')).toBeNull()
})

it('fits the entire map by default and resets both zoom dimensions on reset or floor switch', async () => {
  const { client } = mediaClient()
  render(<Workspace view={closedCase({ rendered_route_maps: [
    { floor_id: 'warehouse', url: '/v1/cases/closed/routes/3/warehouse.svg', alt_text: 'Warehouse route' },
    { floor_id: 'upstairs', url: '/v1/cases/closed/routes/3/upstairs.svg', alt_text: 'Upstairs route' },
  ] })} client={client} cycle={0}/>)
  const map = await screen.findByAltText('Warehouse route')
  expect(map.parentElement).toHaveStyle({ width: '100%', height: '100%' })
  expect(screen.getByRole('button', { name: 'Zoom out' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
  expect(map.parentElement).toHaveStyle({ width: '125%', height: '125%' })
  fireEvent.click(screen.getByRole('button', { name: 'Reset zoom' }))
  expect(map.parentElement).toHaveStyle({ width: '100%', height: '100%' })
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }))
  fireEvent.change(screen.getByRole('combobox', { name: 'Floor' }), { target: { value: 'upstairs' } })
  const upstairs = await screen.findByAltText('Upstairs route')
  expect(upstairs.parentElement).toHaveStyle({ width: '100%', height: '100%' })
})
