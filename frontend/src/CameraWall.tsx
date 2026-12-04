import { useRef, useState } from 'react'
import { Clapperboard, Maximize2, Play } from 'lucide-react'
import { type CaseView } from './controls'
import { type LocalDemo } from './localDemo'
import { Modal, time } from './Workspace'

export function CameraWall({ demo, view }: { demo: LocalDemo; view: CaseView }) {
  const [selected, setSelected] = useState<string>()
  const [failed, setFailed] = useState(false)
  const video = useRef<HTMLVideoElement>(null)
  const recording = demo.recordings.find((item) => item.camera_id === selected)
  const start = Date.parse(demo.starts_at)
  const sightings = (camera: string) => (view.best_hypothesis?.visits ?? []).flatMap((visit, index) =>
    (visit.camera_id ?? visit.camera) === camera && Date.parse(visit.t_in) >= start && Date.parse(visit.t_in) < Date.parse(demo.ends_at)
      ? [{ step: index + 1, at: visit.t_in }] : [])
  const jump = (at: string) => {
    if (!video.current) return
    video.current.currentTime = (Date.parse(at) - start) / 1000
    void video.current.play().catch(() => {})
  }

  return <>
    <div className="recording-grid">
      {demo.recordings.map(({ camera_id, poster }) => {
        const count = sightings(camera_id).length
        return <button type="button" className="recording-tile" key={camera_id} aria-label={'Play ' + camera_id + ' recording'}
          onClick={() => { setFailed(false); setSelected(camera_id) }}>
          <img src={poster} alt="" width={640} height={360}/>
          <span className="recording-mask"/>
          <span className="recording-camera"><Clapperboard size={13}/> {camera_id}</span>
          <span className="recording-expand"><Maximize2 size={15}/></span>
          <span className="recording-play" aria-hidden="true"><Play size={20} fill="currentColor"/></span>
          <span className="recording-caption"><strong>{count ? count + (count === 1 ? ' route sighting' : ' route sightings') : 'No route sightings'}</strong></span>
        </button>
      })}
    </div>
    {recording && <Modal title={recording.camera_id + ' recording'} className="review-dialog" close={() => setSelected(undefined)}>
      <video ref={video} className="large-frame warehouse-player" controls playsInline preload="metadata"
        poster={recording.poster} src={recording.video} onError={() => setFailed(true)}/>
      {failed && <p className="notice error" role="alert">The recording could not play.</p>}
      {sightings(recording.camera_id).length > 0 && <div className="recording-jumps" role="group" aria-label="Jump to a sighting">
        <span>Jump to sighting</span>
        {sightings(recording.camera_id).map(({ step, at }) => <button className="secondary" key={step} onClick={() => jump(at)}><b>{step}</b> {time(at)}</button>)}
      </div>}
      <p className="muted">Full recording, {time(demo.starts_at)}–{time(demo.ends_at)} KST.</p>
    </Modal>}
  </>
}
