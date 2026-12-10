import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Activity, ArrowUpRight, Camera, Check, ChevronRight, CircleAlert, Crosshair, Eye, EyeOff, Film, Grid2X2, Layers, Map, MapPin, Minus, Plus, RotateCcw, VideoOff, X } from 'lucide-react'
import { casePath, type Candidate, type Clip, type CaseView, type Controls, type Decision, type RangeEstimate } from './controls'
import { CameraWall } from './CameraWall'
import { type LocalDemo } from './localDemo'
import { mapColours, mapRoute, readableMap, type MapArea, type MapRoute } from './routeMap'

export const label = (value?: string | null) => value
  ? value.replaceAll('_', ' ').toLowerCase().replace(/^./, (letter) => letter.toUpperCase())
  : 'Unavailable'

const clock = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: 'Asia/Seoul' })
export function time(value?: string) {
  const parsed = value ? Date.parse(value) : NaN
  return Number.isFinite(parsed) ? clock.format(parsed) : '—'
}
const calendar = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Seoul' })
export function dateTime(value?: string | null) {
  const parsed = value ? Date.parse(value) : NaN
  return Number.isFinite(parsed) ? calendar.format(parsed) + ', ' + clock.format(parsed) : '—'
}
// Repeat the date on the end of a range only when it differs from the start.
export function timeRange(start?: string | null, end?: string | null) {
  if (!end || !Number.isFinite(Date.parse(end))) return dateTime(start)
  const sameDay = start && Number.isFinite(Date.parse(start)) && calendar.format(Date.parse(start)) === calendar.format(Date.parse(end))
  return dateTime(start) + ' – ' + (sameDay ? time(end) : dateTime(end))
}
export const pendingReview = (candidate: Candidate) => candidate.decision_state === 'UNREVIEWED'

const clipStates: Record<string, string> = {
  HOLD: 'Clip on temporary hold', CONFIRMED: 'Clip kept with case', RELEASED: 'Clip released for cleanup',
}
export const clipStateLabel = (state?: string | null) => state ? clipStates[state] ?? label(state) : 'No clip yet'

// Routing reports long gaps on route visits, so candidates are matched to visits by tracklet.
export function candidateSignals(view: Pick<CaseView, 'best_hypothesis' | 'alternatives'>, candidate: Candidate) {
  const routes = [view.best_hypothesis, ...(view.alternatives ?? [])].filter((route) => !!route)
  const gaps = routes.flatMap((route) => route.visits
    .filter((visit) => visit.tracklet_ids?.includes(candidate.tracklet_id) && (visit.long_gap || visit.flags?.includes('LONG_GAP')))
    .map(() => route))
  return {
    longGap: gaps.length > 0 || !!candidate.flags?.includes('LONG_GAP'),
    needsConfirmation: pendingReview(candidate) &&
      (!!candidate.requires_confirmation || gaps.some((route) => route.requires_confirmation)),
  }
}

export function Modal({ title, close, children, className }: { title: string; close: () => void; children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])
  return (
    <dialog ref={ref} className={className} onCancel={(event) => { event.preventDefault(); close() }} aria-labelledby="dialog-title">
      <div className="dialog-head"><h2 id="dialog-title">{title}</h2><button className="icon-button" aria-label="Close dialog" onClick={close}><X size={19}/></button></div>
      {children}
    </dialog>
  )
}

export function useMedia(client: Controls | undefined, path: string | undefined, mime: string, cycle?: number, identity = path) {
  const [image, setImage] = useState<{ identity: string; src: string; blob: Blob }>()
  const [failure, setFailure] = useState<{ identity: string; error: string }>()
  const held = useRef<string | undefined>(undefined)
  useEffect(() => () => {
    if (held.current) URL.revokeObjectURL(held.current)
    held.current = undefined
  }, [])
  useEffect(() => {
    if (!client || !path || !identity) return
    const abort = new AbortController()
    client.media(path, mime, abort.signal).then((blob) => {
      if (abort.signal.aborted) return
      const src = URL.createObjectURL(blob)
      if (held.current) URL.revokeObjectURL(held.current)
      held.current = src
      setImage({ identity, src, blob })
      setFailure(undefined)
    }).catch((error: unknown) => {
      if (abort.signal.aborted) return
      setFailure({ identity, error: error instanceof Error ? error.message : 'Media unavailable.' })
    })
    return () => abort.abort()
  }, [client, path, mime, cycle, identity])
  const current = image?.identity === identity ? image : undefined
  return { src: current?.src, blob: current?.blob, error: failure?.identity === identity ? failure?.error : undefined }
}

function CameraPanel({ view, client, cycle }: { view: CaseView; client?: Controls; cycle: number }) {
  const [now, setNow] = useState(0)
  useEffect(() => {
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 5_000)
    return () => window.clearInterval(timer)
  }, [])
  const expiresAt = view.live?.expires_at ? Date.parse(view.live.expires_at) : NaN
  const observedAt = view.live?.observed_at ? Date.parse(view.live.observed_at) : NaN
  const expired = now > 0 && Number.isFinite(expiresAt) && expiresAt <= now
  const stale = now > 0 && !expired && Number.isFinite(observedAt) && now - observedAt > 15_000
  const livePath = view.live?.stream_url && !expired ? casePath(view.case_id) + '/live' : undefined
  const live = useMedia(client, livePath, 'image/jpeg', cycle, view.live?.camera_id)
  const [expanded, setExpanded] = useState<string | null>(null)
  const watched = [...new Set(view.watch.map((item) => item.camera_id))]
    .filter((id) => id !== view.live?.camera_id)
  return (
    <>
      <div className="live-area">
        {live.src ? <button className="camera-tile live-tile" onClick={() => setExpanded(view.live!.camera_id)} aria-label="Expand live camera frame">
          <img src={live.src} alt={'Latest snapshot from ' + view.live?.camera_id}/>
          <span className="camera-shade"/>
          <span className="feed-flag"><i className={'dot ' + (!live.error && !stale ? 'green' : '')}/>{live.error ? 'Unavailable' : stale ? 'Stale frame' : 'Fresh frame'}</span>
          <span className="camera-caption"><span><small>{dateTime(view.live?.observed_at)} KST</small><strong>{view.live?.camera_id}</strong></span><ArrowUpRight size={17}/></span>
        </button> : <div className="media-empty"><VideoOff size={28}/><strong>No camera frame available</strong>
          <span>{view.lifecycle === 'CLOSED' || view.lifecycle === 'SAVED'
            ? 'Search is closed. Use Route map and Case recordings to review the recorded evidence.'
            : expired ? 'The last published frame expired.' : live.error ?? 'A frame will appear when Controls publishes one for this case.'}</span>
        </div>}
        {watched.length > 0 && <div className="observed-cameras" aria-label="Cameras on watch">
          <strong>Cameras on watch</strong>
          {watched.map((id) => <span key={id}><Camera size={15}/>{id}</span>)}
        </div>}
      </div>
      {expanded && <Modal title={expanded} close={() => setExpanded(null)}>
        {live.src && view.live?.camera_id === expanded ? <img className="large-frame" src={live.src} alt={'Latest snapshot from ' + expanded}/>
        : <p className="muted">The frame is no longer available.</p>}
      </Modal>}
    </>
  )
}

const mapLayers: [string, string, ReactNode][] = [
  ['OBSERVED', 'Sightings in order', <><path d="M8 8H24" stroke="#fff" strokeWidth="2"/><circle cx="7" cy="8" r="6.5" fill={mapColours.observed}/><path d="M18 4l6 4-6 4z" fill="#fff"/><text x="7" y="11.5" textAnchor="middle" fontSize="10" fontWeight="750" fill="#0f172a">1</text></>],
  ['INFERRED', 'Estimated walkway route', <path d="M1 8H23" stroke={mapColours.inferred} strokeWidth="2" strokeDasharray="5 3.5"/>],
  ['SEARCH_AREA', 'Possible area', <path d="M2 8H22" stroke={mapColours.area} strokeWidth="11" strokeOpacity=".55"/>],
  ['LAST_POSITION', 'Last confirmed', <circle cx="12" cy="8" r="6" fill={mapColours.last} stroke="#fff" strokeWidth="2"/>],
  ['CAMERAS', 'Camera', <path d="M4 3h11v10H4zM16 7l5-3v8l-5-3z" fill={mapColours.camera} stroke="#fff" strokeWidth="1.2"/>],
]

export function MapLegend({ layers, estimate }: { layers: string[]; estimate?: { shown: boolean; toggle: () => void } }) {
  const shown = mapLayers.filter(([layer]) => layers.includes(layer))
  if (!shown.length) return null
  return <ul className="map-legend" aria-label="Map legend">
    {shown.map(([layer, label, sample]) => {
      const content = <><svg width="24" height="16" viewBox="0 0 24 16" fill="none" aria-hidden="true">{sample}</svg>{label}</>
      return <li key={layer}>{layer === 'INFERRED' && estimate
        ? <button type="button" aria-pressed={estimate.shown} onClick={estimate.toggle}
            title={(estimate.shown ? 'Hide' : 'Show') + ' Routing\'s estimate along known walkways between sightings'}>
            {content}{estimate.shown ? <Eye size={14}/> : <EyeOff size={14}/>}</button>
        : content}</li>
    })}
  </ul>
}

export function useReadableMap(blob: Blob | undefined, src: string | undefined, unit: number, route: MapRoute, area?: MapArea) {
  // Polling returns equal but new objects; only a real change should redraw the map.
  const routeKey = JSON.stringify({ route, area })
  const [styled, setStyled] = useState<{ blob: Blob; src?: string }>()
  useEffect(() => {
    if (!blob) return
    let live = true
    new Response(blob).text().then((text) => {
      const drawn = JSON.parse(routeKey) as { route: MapRoute; area?: MapArea }
      const svg = live ? readableMap(text, unit, drawn.route, drawn.area) : undefined
      if (live) setStyled({ blob, src: svg && URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' })) })
    }).catch(() => { if (live) setStyled({ blob }) })
    return () => { live = false }
  }, [blob, unit, routeKey])
  useEffect(() => () => { if (styled?.src) URL.revokeObjectURL(styled.src) }, [styled])
  // Fall back to the original image if it cannot be restyled.
  return blob && styled?.blob === blob ? styled.src ?? src : undefined
}

/** Zoom and centre that show all sightings with their surroundings. */
function routeFocus({ steps }: MapRoute, fit: number, size: { width: number; height: number }) {
  const points = steps.flatMap(({ first, last }) => [first, last])
  if (!points.length) return { zoom: 1, x: 0, y: 0 }
  const [xs, ys] = [points.map(({ x }) => x), points.map(({ y }) => y)]
  const [left, right, top, bottom] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)]
  // Leave room around the route for name tags and nearby cameras.
  const room = Math.min(size.width * fit / (right - left + 240), size.height * fit / (bottom - top + 240))
  return { zoom: Math.min(2.5, Math.max(1, Math.floor(room * 4) / 4)), x: (left + right) / 2, y: (top + bottom) / 2 }
}

function RoutePanel({ view, client, onPick, estimate }: {
  view: CaseView; client?: Controls; onPick?: (candidate: Candidate) => void; estimate: { shown: boolean; toggle: () => void }
}) {
  const [floor, setFloor] = useState<string>()
  // Undefined follows the route until the operator zooms.
  const [chosenZoom, setZoom] = useState<number>()
  const map = view.rendered_route_maps.find((item) => item.floor_id === floor) ?? view.rendered_route_maps[0]
  const media = useMedia(client, map?.url, 'image/svg+xml')
  const viewport = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState({ width: 760, height: 480 })
  useEffect(() => {
    const element = viewport.current
    if (!element || typeof ResizeObserver === 'undefined') return
    // offset sizes ignore scrollbars, so zooming does not trigger another resize.
    const observer = new ResizeObserver(() => {
      if (element.offsetWidth && element.offsetHeight) setSize({ width: element.offsetWidth, height: element.offsetHeight })
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  const fit = Math.max((map?.width ?? 1200) / size.width, (map?.height ?? 800) / size.height)
  const route = { ...mapRoute(view.best_hypothesis, map?.floor_id), hideEstimate: !estimate.shown }
  const focus = routeFocus(route, fit, size)
  const zoom = chosenZoom ?? focus.zoom
  const centre = useRef({ x: .5, y: .5 })
  // Map position as a fraction of the zoomed image, which is letterboxed inside the viewport.
  const focusX = .5 + (focus.x - (map?.width ?? 1200) / 2) / fit / size.width
  const focusY = .5 + (focus.y - (map?.height ?? 800) / 2) / fit / size.height
  const zoomTo = (next: number) => {
    if (zoom === 1) centre.current = { x: focusX, y: focusY }
    setZoom(Math.min(3, Math.max(1, next)))
  }
  // Smaller markers on narrow screens, where full-size ones would cover each other.
  const compact = Math.min(1, Math.max(.6, size.width / 600))
  const src = useReadableMap(media.blob, media.src, Math.round(fit / zoom * compact * 20) / 20 || .05, route)
  const error = media.error
  const following = chosenZoom === undefined
  useLayoutEffect(() => {
    const element = viewport.current
    if (!element || !src) return
    if (following) centre.current = { x: focusX, y: focusY }
    const { x, y } = centre.current
    element.scrollLeft = x * element.scrollWidth - element.clientWidth / 2
    element.scrollTop = y * element.scrollHeight - element.clientHeight / 2
    // `src` only matters for the first paint; redrawing must not undo the operator's panning.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [zoom, following, focusX, focusY, size, !src])
  return <div className="map-shell">
    {view.route_presentation?.position_state === 'UNKNOWN' && <p className="notice" role="status">No accepted position is available for this route revision. A floor plan alone does not indicate a tracked route. Check candidate decisions and reported Routing errors.</p>}
    <div className="map-controls">
      {map ? <label><Layers size={16}/><select aria-label="Floor" value={map.floor_id} onChange={(event) => { setFloor(event.target.value); setZoom(undefined) }}>
        {view.rendered_route_maps.map((item) => <option key={item.floor_id}>{item.floor_id}</option>)}
      </select></label> : null}
      {src && <MapLegend layers={view.route_presentation?.shown_layers ?? []} estimate={estimate}/>}
      {src && <div className="zoom">
        <button className="icon-button" aria-label="Zoom out" disabled={zoom <= 1} onClick={() => zoomTo(zoom - .25)}><Minus size={16}/></button>
        {focus.zoom > 1 && <button className="icon-button" aria-label="Focus on route" title="Focus on route" disabled={following} onClick={() => setZoom(undefined)}><Crosshair size={15}/></button>}
        <button className="icon-button" aria-label="Reset zoom" title="Fit entire map to window" disabled={zoom === 1} onClick={() => setZoom(1)}><RotateCcw size={15}/></button>
        <button className="icon-button" aria-label="Zoom in" disabled={zoom >= 3} onClick={() => zoomTo(zoom + .25)}><Plus size={16}/></button>
      </div>}
    </div>
    <div className="map-viewport" ref={viewport} onScroll={({ currentTarget: area }) => {
      centre.current = { x: (area.scrollLeft + area.clientWidth / 2) / area.scrollWidth, y: (area.scrollTop + area.clientHeight / 2) / area.scrollHeight }
    }} tabIndex={src ? 0 : undefined} aria-label="Route map viewport">
      {src ? <div className="map-image" style={{ width: zoom * 100 + '%', height: zoom * 100 + '%' }}>
        <img src={src} alt={map?.alt_text || 'Case route map'}/>
      </div> : <div className="media-empty"><Map size={28}/><strong>{error || (map ? 'Loading route map…' : 'Route map unavailable')}</strong></div>}
    </div>
    <LocationCard view={view}/>
    <RouteSightings view={view} client={client} onPick={onPick}/>
  </div>
}

const positionStates: Record<string, { title: string; note: string }> = {
  OBSERVED: { title: 'In camera view', note: 'The latest accepted sighting is still open.' },
  LAST_SEEN: { title: 'Last seen', note: 'This is the last accepted sighting, not a current position.' },
  LOST: { title: 'Out of camera coverage', note: 'The map shows an estimated search area, not a confirmed position.' },
  UNKNOWN: { title: 'Position unknown', note: 'Routing has no current position estimate.' },
}
const rangeSources: Record<RangeEstimate['source'], string> = {
  OBSERVED: 'from camera observations', INFERRED: 'inferred from walking paths',
  MIXED: 'observed and inferred', FALLBACK: '',
}
// A FALLBACK range is a system default, so it must not read as a measurement.
function rangeText(range?: RangeEstimate | null) {
  if (!range || range.source === 'FALLBACK') return 'Not enough observations'
  const digits = range.unit === 'm' ? 0 : 1
  const [low, high] = [range.minimum.toFixed(digits), range.maximum.toFixed(digits)]
  return (low === high ? low : low + '–' + high) + ' ' + range.unit + ' · ' + rangeSources[range.source]
}

function LocationCard({ view }: { view: CaseView }) {
  const { estimate, route_presentation: presentation } = view
  const state = positionStates[presentation?.position_state ?? 'UNKNOWN']
  const searchArea = presentation?.shown_layers?.includes('SEARCH_AREA')
  if (!estimate?.last_observed_camera && !searchArea && (presentation?.position_state ?? 'UNKNOWN') === 'UNKNOWN') return null
  return <section className="location-card" aria-label="Location estimate">
    <header><MapPin size={17}/><div><strong>{state.title}</strong><p>{state.note}</p></div></header>
    <dl>
      <div><dt>Last observed</dt><dd>{estimate?.last_observed_camera ?? 'Unavailable'}
        {estimate?.last_observed_time && <small>{dateTime(estimate.last_observed_time)} KST</small>}</dd></div>
      <div><dt>Walking speed</dt><dd>{rangeText(estimate?.speed_range)}</dd></div>
      <div><dt>Route distance</dt><dd>{rangeText(estimate?.distance_range)}</dd></div>
      {searchArea && <div><dt>Search area</dt><dd>{presentation?.search_area_as_of ? 'As of ' + dateTime(presentation.search_area_as_of) + ' KST' : 'Shown on the map'}
        {estimate?.valid_until && <small>Valid until {dateTime(estimate.valid_until)} KST</small>}</dd></div>}
    </dl>
  </section>
}

const sightingLabel = (candidate: Candidate, position: number, total: number) =>
  'Open sighting' + (total > 1 ? ' ' + (position + 1) : '') + ' · ' + label(candidate.decision_state)

function RouteSightings({ view, client, onPick }: { view: CaseView; client?: Controls; onPick?: (candidate: Candidate) => void }) {
  const [clipId, setClipId] = useState<string>()
  const publishedClips = (view.clips ?? []).filter((clip) => clip.state === 'CONFIRMED' && clip.status === 'READY' && clip.url)
  const selectedClip = publishedClips.find((clip) => clip.clip_id === clipId)
  const visits = view.best_hypothesis?.visits ?? []
  const alternatives = (view.alternatives ?? []).filter((route) => route.visits.length)
  if (!visits.length && !alternatives.length) return null

  return <div className="route-sightings">
    {visits.length > 0 && <>
      <h3>Route sightings ({visits.length})</h3>
      <ol className="ops-timeline">{visits.map((visit, index) => {
        const camera = visit.camera_id ?? visit.camera ?? 'Camera unavailable'
        const sightings = view.candidates.filter((item) => visit.tracklet_ids?.includes(item.tracklet_id))
        // Clips the operator can already reach through a sighting's evidence are not listed twice.
        const clips = publishedClips.filter((clip) => clip.tracklet_id && visit.tracklet_ids?.includes(clip.tracklet_id)
          && !(onPick && sightings.some((candidate) => candidate.candidate_id === clip.candidate_id)))
        return <li key={visit.visit_id ?? visit.id ?? index}>
          <span className="route-step" aria-hidden="true">{index + 1}</span>
          <strong>{camera}</strong>
          <small>{visit.source === 'LAST_KNOWN' ? dateTime(visit.t_in) + ' KST · Reported last known'
            : visit.open ? 'Since ' + dateTime(visit.t_in) + ' KST' : timeRange(visit.t_in, visit.t_out) + ' KST'}</small>
          {(visit.long_gap || visit.flags?.includes('LONG_GAP')) && <span className="signal">Long gap before this sighting</span>}
          {onPick && sightings.map((candidate, position) => <button className="route-open" key={candidate.candidate_id} onClick={() => onPick(candidate)}
            aria-label={sightingLabel(candidate, position, sightings.length) + ', ' + camera + ', route step ' + (index + 1)}>
            <QueueThumbnail client={client} path={candidate.thumbnail_refs?.[0]}/>
            <span>{sightingLabel(candidate, position, sightings.length)}<small>Photos and video</small></span><ChevronRight size={16}/></button>)}
          {client && clips.map((clip, position) => <button type="button" className="link-button" key={clip.clip_id}
            aria-label={`Play clip ${position + 1} for sighting ${index + 1}, ${camera}`}
            onClick={() => setClipId(clip.clip_id)}>Play clip{clips.length > 1 ? ` ${position + 1}` : ''}</button>)}
        </li>
      })}</ol>
    </>}
    {alternatives.length > 0 && <details>
      <summary>Alternative routes ({alternatives.length})</summary>
      <ol>{alternatives.map((route, index) => <li key={route.id ?? index}>
        {route.visits.map((visit) => visit.camera_id ?? visit.camera ?? 'Unknown camera').join(' → ')}
      </li>)}</ol>
    </details>}
    {client && selectedClip?.url && <Modal title={`${selectedClip.camera_id ?? 'Camera'} sighting clip`} close={() => setClipId(undefined)}>
      <VideoPlayback client={client} path={selectedClip.url} title="Sighting clip"/>
    </Modal>}
  </div>
}

function MergedVideoPanel({ view, client, requestExport, busy }: {
  view: CaseView; client?: Controls; requestExport?: () => void; busy?: boolean
}) {
  const merged = view.export
  const preparing = view.lifecycle === 'EXPORTING' || ['PENDING', 'PROCESSING'].includes(merged?.status ?? '')
  const failed = ['FAILED', 'UNAVAILABLE'].includes(merged?.status ?? '')
  const confirmed = (view.clips ?? []).filter((clip) => clip.state === 'CONFIRMED')
  const clipsReady = confirmed.length > 0 && confirmed.every((clip) => clip.status === 'READY' && clip.url)
  const ready = !preparing && merged?.status === 'READY' && merged.url
  return <div className="merged-video-panel">
    <p className="muted">Confirmed sighting clips in route order, with short context before and after each sighting. Not full camera recordings.</p>
    {ready && client ? <VideoPlayback key={merged.export_request_id ?? merged.url} client={client}
      path={merged.url!} title="Merged case video" download={view.case_id + '.mp4'}/>
    : <div className="media-empty">
      <Film size={28}/>
      {preparing ? <><strong>Preparing merged video</strong><span role="status">Clip worker is assembling the confirmed clips. This panel updates automatically.</span></>
      : <>
        <strong>{failed ? 'Merged video could not be generated' : 'Merged video has not been generated'}</strong>
        {failed && <span role="alert">{label(merged?.status)}{merged?.error_code && ' · ' + label(merged.error_code)}</span>}
        <span>{!confirmed.length
          ? 'Confirm the correct candidates first, then wait for their clips and route recalculation.'
          : !clipsReady ? 'Waiting for all confirmed clips to be ready.'
          : requestExport ? 'Generate the merged video after completing your candidate review.'
          : 'An operator with case export permission can generate the merged video.'}</span>
        {requestExport && <>
          <button className="primary" disabled={busy || !clipsReady} onClick={requestExport}>
            {failed ? 'Retry merged video' : 'Generate merged video'}
          </button>
          <span>Export finalizes the case and ends candidate review.</span>
        </>}
      </>}
    </div>}
  </div>
}

export function Workspace({ view, client, cycle, requestExport, busy, onPick, demo }: {
  view: CaseView; client?: Controls; cycle: number; requestExport?: () => void; busy?: boolean
  onPick?: (candidate: Candidate) => void; demo?: LocalDemo
}) {
  const recorded = ['CLOSED', 'SAVED', 'EXPORTING'].includes(view.lifecycle)
  const [tab, setTab] = useState<'wall' | 'cameras' | 'route'>(
    ['CLOSED', 'SAVED', 'EXPORTING'].includes(view.lifecycle ?? '') ? 'route' : 'cameras'
  )
  const [showEstimate, setShowEstimate] = useState(true)
  const frameCount = Number(Boolean(view.live?.stream_url))
  return <section className="panel monitor" aria-labelledby="monitor-title">
    <header className="panel-head">
      <div><h2 id="monitor-title">Monitoring workspace</h2><p>Controls API · Case media</p></div>
      <div className="view-switch" aria-label="Monitoring view">
        {demo && <button aria-pressed={tab === 'wall'} onClick={() => setTab('wall')}><Grid2X2 size={15}/> Cameras</button>}
        <button aria-pressed={tab === 'cameras'} onClick={() => setTab('cameras')}>
          {recorded ? <Film size={15}/> : <Camera size={15}/>} {recorded ? 'Merged video' : 'Live preview'}
        </button>
        <button aria-pressed={tab === 'route'} onClick={() => setTab('route')}><Map size={15}/> Route map</button>
      </div>
    </header>
    {tab === 'wall' && demo ? <CameraWall demo={demo} view={view}/>
    : tab === 'cameras' ? recorded
      ? <MergedVideoPanel view={view} client={client} requestExport={requestExport} busy={busy}/>
      : <CameraPanel view={view} client={client} cycle={cycle}/>
    : <RoutePanel view={view} client={client} onPick={onPick}
      estimate={{ shown: showEstimate, toggle: () => setShowEstimate((shown) => !shown) }}/>}
    <div className="panel-foot"><span>{recorded ? 'Recorded case evidence' : <><i className={'dot ' + (frameCount ? 'green' : '')}/>{frameCount} {'published feed' + (frameCount === 1 ? '' : 's')}</>}</span><span>All times KST</span></div>
  </section>
}

// Queues can be long, so a crop is requested only when its row approaches the viewport.
function QueueThumbnail({ client, path }: { client?: Controls; path?: string }) {
  const ref = useRef<HTMLSpanElement>(null)
  const [visible, setVisible] = useState(() => typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    if (visible || !ref.current) return
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) setVisible(true)
    }, { rootMargin: '200px' })
    observer.observe(ref.current)
    return () => observer.disconnect()
  }, [visible])
  const { src } = useMedia(client, visible ? path : undefined, 'image/*')
  return <span className="candidate-icon" ref={ref}>{src ? <img src={src} alt=""/> : <Eye size={17}/>}</span>
}

export function ReviewQueue({ view, client, onPick }: {
  view: Pick<CaseView, 'candidates' | 'best_hypothesis' | 'alternatives'>; client?: Controls; onPick: (candidate: Candidate) => void
}) {
  const [filter, setFilter] = useState('pending')
  const items = view.candidates
  const pending = items.filter(pendingReview)
  const visible = filter === 'pending' ? pending : items
  return <aside className="panel review" aria-labelledby="review-heading">
    <header className="panel-head"><div><h2 id="review-heading">Review queue</h2><p>{pending.length} awaiting review</p></div><div className="panel-icon"><Crosshair size={18}/></div></header>
    <div className="queue-filters" aria-label="Candidate filter">
      <button aria-pressed={filter === 'pending'} onClick={() => setFilter('pending')}>Pending <span>{pending.length}</span></button>
      <button aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>All <span>{items.length}</span></button>
    </div>
    <div className="queue-list">
      {visible.map((candidate) => {
        const { longGap, needsConfirmation } = candidateSignals(view, candidate)
        return <button className="candidate" onClick={() => onPick(candidate)} key={candidate.candidate_id}>
          <QueueThumbnail client={client} path={candidate.thumbnail_refs?.[0]}/>
          <span className="candidate-copy"><strong>{candidate.camera_id ?? 'Unknown camera'}</strong>
            <small>{dateTime(candidate.t_start)}</small>
            <small>{pendingReview(candidate) ? (candidate.flags?.includes('EARLY_REVIEW') ? 'Review suggested' : 'Pending') : label(candidate.decision_state)} · {clipStateLabel(candidate.clip_state)}</small>
            {needsConfirmation && <span className="signal">Needs confirmation</span>}
            {longGap && <span className="signal">Long gap</span>}
          </span>
          <span className="match">{candidate.appearance_score == null ? 'No score' : candidate.appearance_score.toFixed(3)}</span>
          <ChevronRight size={15}/>
        </button>
      })}
      {visible.length === 0 && <p className="queue-empty">No {filter === 'pending' ? 'pending ' : ''}candidates.</p>}
    </div>
  </aside>
}

export function CaseVideo({ client, path, title, download }: {
  client: Controls; path: string; title: string; download?: string
}) {
  const [open, setOpen] = useState(false)
  return <details className="case-video" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>{title}</summary>
    {open && <VideoPlayback key={path} client={client} path={path} title={title} download={download}/>}
  </details>
}

function VideoPlayback({ client, path, title, download }: {
  client: Controls; path: string; title: string; download?: string
}) {
  const { src, error } = useMedia(client, path, 'video/mp4')
  const [playbackError, setPlaybackError] = useState(false)
  if (error) return <p className="notice error" role="alert">{error}</p>
  if (!src) return <p role="status">Loading video…</p>
  return <>
    <video className="large-frame" src={src} controls playsInline aria-label={title}
      onError={() => setPlaybackError(true)}/>
    {playbackError && <p className="notice error" role="alert">This video could not be played.</p>}
    {download && <a className="case-video-download" href={src} download={download}>Download MP4</a>}
  </>
}

export function EvidenceImage({ client, path, alt }: { client?: Controls; path?: string | null; alt: string }) {
  const { src, error } = useMedia(client, path ?? undefined, 'image/*')
  return src ? <img src={src} alt={alt}/>
    : <span className="evidence-empty" data-loading={path && !error ? true : undefined}>{!path ? 'Image unavailable' : error ?? 'Loading image…'}</span>
}

function EvidenceComparison({ client, reference, crops }: { client?: Controls; reference?: string | null; crops: string[] }) {
  const [selected, setSelected] = useState(0)
  const index = Math.min(selected, Math.max(crops.length - 1, 0))
  return <div className="evidence-comparison">
    <figure><EvidenceImage client={client} path={reference} alt="Reference photo of the missing person"/><figcaption>Reference photo</figcaption></figure>
    <figure><EvidenceImage client={client} path={crops[index]} alt={'Candidate crop ' + (index + 1)}/>
      <figcaption>Candidate{crops.length > 1 && ' · crop ' + (index + 1) + ' of ' + crops.length}</figcaption></figure>
    {crops.length > 1 && <div className="evidence-crops" role="group" aria-label="Candidate crops">
      {crops.map((path, position) => <button type="button" key={path} aria-pressed={position === index}
        aria-label={'Show crop ' + (position + 1)} onClick={() => setSelected(position)}>
        <EvidenceImage client={client} path={path} alt=""/></button>)}
    </div>}
  </div>
}

export function CandidateDialog({ candidate, view, reference, clip, client, close, submit, canReview, busy, error }: {
  candidate: Candidate; view: Pick<CaseView, 'best_hypothesis' | 'alternatives'>; reference?: string | null
  clip?: Clip; client?: Controls; close: () => void; submit: (decision: Decision) => void;
  canReview: boolean; busy: boolean; error?: string
}) {
  const { longGap, needsConfirmation } = candidateSignals(view, candidate)
  return <Modal title="Candidate review" className="review-dialog" close={close}>
    <EvidenceComparison key={candidate.candidate_id} client={client} reference={reference} crops={candidate.thumbnail_refs ?? []}/>
    {(longGap || needsConfirmation) && <div className="notice candidate-gap" role="status">
      <CircleAlert size={18} aria-hidden="true"/>
      <div><strong>{longGap ? 'Long gap before this sighting' : 'Confirmation required'}</strong>
        {longGap && <p>Compare the reference photo and clip before confirming the match.</p>}
        {needsConfirmation && <p>Routing will not use this sighting in the main route until an operator confirms it.</p>}</div>
    </div>}
    <dl className="candidate-details">
      <div><dt>Candidate</dt><dd>{candidate.candidate_id}</dd></div>
      <div><dt>Camera</dt><dd>{candidate.camera_id ?? 'Unknown'}</dd></div>
      <div><dt>Observed</dt><dd>{timeRange(candidate.t_start, candidate.t_end)} KST</dd></div>
      <div><dt>Appearance similarity</dt><dd>{candidate.appearance_score == null ? 'Unavailable' : candidate.appearance_score.toFixed(3)} · ranking signal, not identity probability</dd></div>
      <div><dt>Decision state</dt><dd>{label(candidate.decision_state)}</dd></div>
      <div><dt>Clip preservation</dt><dd>{clipStateLabel(candidate.clip_state)}</dd></div>
    </dl>
    {client && (clip?.status === 'READY' && clip.url
      ? <CaseVideo client={client} path={clip.url} title="Candidate clip"/>
      : <p className="muted">Candidate clip · {clip ? label(clip.status) : 'Unavailable'}
        {clip?.error_code && ' · ' + label(clip.error_code)}</p>)}
    {error && <p role="alert" className="notice error">{error}</p>}
    {canReview && pendingReview(candidate) && <div className="dialog-actions">
      <button className="secondary" disabled={busy} onClick={() => submit('REJECT')}><X size={16}/> Reject</button>
      <button className="primary" disabled={busy} onClick={() => submit('CONFIRM')}><Check size={16}/> Confirm match</button>
    </div>}
  </Modal>
}

export function CaseProgress({ view }: { view: CaseView }) {
  const states = Object.entries(view.search_progress.jobs_by_state ?? {})
  return <section className="panel progress" aria-labelledby="progress-title">
    <header className="panel-head"><div><h2 id="progress-title">Search activity</h2><p>{view.stop_reason ? label(view.stop_reason) : view.search_progress.processing_message ?? 'Case processing and coverage'}</p></div><Activity size={18}/></header>
    <div className="progress-stats">
      <div><strong>{view.search_progress.jobs_total ?? '—'}</strong><span>Search jobs</span></div>
      <div><strong>{view.search_progress.processed_camera_seconds == null ? '—'
        : Math.round(view.search_progress.processed_camera_seconds)}</strong><span>Camera seconds processed</span></div>
      <div><strong>{view.unobserved_windows.length}</strong><span>Coverage gaps</span></div>
      <div><strong>{view.errors.length}</strong><span>Reported errors</span></div>
    </div>
    {(states.length > 0 || view.unobserved_windows.length > 0 || view.errors.length > 0) && <details>
      <summary>View activity details</summary>
      <ul>{states.map(([state, count]) => <li key={state}>{label(state)} · {count}</li>)}
      {view.errors.map((error, index) => <li key={'error-' + index}>{error.camera_id && error.camera_id + ' · '}{error.message ?? error.error ?? error.code ?? 'Backend reported an error'}</li>)}
      {view.unobserved_windows.map((gap, index) => <li key={'gap-' + index}>{gap.camera_id ?? 'Coverage gap'} · {gap.reason ?? 'Unobserved window'}
        {gap.t_from && ' · ' + (gap.t_to === 'OPEN' ? dateTime(gap.t_from) + ' KST onward' : timeRange(gap.t_from, gap.t_to) + ' KST')}</li>)}</ul>
    </details>}
  </section>
}
