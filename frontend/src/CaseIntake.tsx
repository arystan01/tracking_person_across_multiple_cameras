import { useEffect, useRef, useState, type FormEvent } from 'react'
import { CropEditor } from './CropEditor'
import { fullCrop } from './crop'
import { FolderKanban, ImagePlus, Plus } from 'lucide-react'

const formatted = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

function localTime(timestamp: number) {
  const parts = Object.fromEntries(formatted.formatToParts(timestamp).map(({ type, value }) => [type, value]))
  return { date: [parts.year, parts.month, parts.day].join('-'), time: [parts.hour, parts.minute, parts.second].join(':') }
}

function PhotoCanvas({ src, rotation, crop, className, name }: Photo & { className: string; name: string }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const image = new Image()
    image.onload = () => {
      const target = canvas.current
      if (!target || crop[0] >= crop[2] || crop[1] >= crop[3]) return
      drawPhoto(target, image, { src, rotation, crop }, 700)
      target.style.setProperty('--photo-ratio', String(target.width / target.height))
    }
    image.src = src
    return () => { image.onload = null }
  }, [src, rotation, crop])
  return <canvas ref={canvas} className={className} role="img" aria-label={name}/>
}

type Photo = { src: string; rotation: number; crop: number[] }

type IntakeFields = { title: string; camera: string; notes: string; known: string; end: string; photo?: Photo }

function drawPhoto(target: HTMLCanvasElement, image: HTMLImageElement, { rotation, crop }: Photo, maxSize: number) {
  const sideways = rotation % 180 !== 0
  const w = sideways ? image.naturalHeight : image.naturalWidth
  const h = sideways ? image.naturalWidth : image.naturalHeight
  const cropWidth = w * (crop[2] - crop[0]) / 100
  const cropHeight = h * (crop[3] - crop[1]) / 100
  const scale = Math.min(1, maxSize / Math.max(cropWidth, cropHeight))
  target.width = Math.max(1, Math.round(cropWidth * scale))
  target.height = Math.max(1, Math.round(cropHeight * scale))
  const ctx = target.getContext('2d')
  if (!ctx) throw Error('Unable to prepare this photo.')
  ctx.fillStyle = '#000'
  ctx.fillRect(0, 0, target.width, target.height)
  ctx.scale(scale, scale)
  ctx.translate(w / 2 - w * crop[0] / 100, h / 2 - h * crop[1] / 100)
  ctx.rotate(rotation * Math.PI / 180)
  ctx.drawImage(image, -image.naturalWidth / 2, -image.naturalHeight / 2)
}

export async function preparePhoto(photo: Photo) {
  const image = new Image()
  image.src = photo.src
  await image.decode().catch(() => { throw Error('Choose a readable JPEG or PNG photo.') })
  const canvas = document.createElement('canvas')
  drawPhoto(canvas, image, photo, 1400)
  return new Promise<File>((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(new File([blob], 'reference.jpg', { type: 'image/jpeg' }))
      else reject(Error('Unable to prepare this photo.'))
    }, 'image/jpeg', 0.9)
  })
}

export function CaseIntake({ locations, locationKey, period, submit }: {
  locations: Record<string, string>
  locationKey?: string
  period?: { start: string; end: string }
  submit: (fields: IntakeFields) => Promise<void>
}) {
  const [src, setSrc] = useState('')
  const [fileError, setFileError] = useState('')
  const [rotation, setRotation] = useState(0)
  const [crop, setCrop] = useState(fullCrop)
  const [openedAt] = useState(Date.now)
  const known = localTime(period ? Date.parse(period.start) : openedAt - 15 * 60_000)
  const end = localTime(period ? Date.parse(period.end) : openedAt)
  const [busy, setBusy] = useState(false)
  const [reading, setReading] = useState(false)
  const [error, setError] = useState('')
  const generation = useRef(0)

  function readFile(file?: File) {
    const requestId = ++generation.current
    setSrc(''); setFileError(''); setReading(false); setRotation(0); setCrop(fullCrop)
    if (!file) return
    setError('')
    if (!['image/jpeg', 'image/png'].includes(file.type) && (file.type || !/\.(jpe?g|png)$/i.test(file.name))) {
      setFileError('Choose a JPEG or PNG photo.'); return
    }
    if (file.size > 10 * 1024 * 1024) { setFileError('Use an image no larger than 10 MiB.'); return }
    const reader = new FileReader()
    setReading(true)
    reader.onload = async () => {
      if (requestId !== generation.current) return
      const image = new Image()
      image.src = String(reader.result)
      try {
        await image.decode()
        if (requestId === generation.current) setSrc(image.src)
      } catch {
        if (requestId === generation.current) setFileError('Choose a readable JPEG or PNG photo.')
      } finally {
        if (requestId === generation.current) setReading(false)
      }
    }
    reader.onerror = () => {
      if (requestId !== generation.current) return
      setFileError('Unable to read this photo.'); setReading(false)
    }
    reader.readAsDataURL(file)
  }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    setError('')
    if (!src || crop[0] >= crop[2] || crop[1] >= crop[3]) {
      setError(src ? 'Set the crop edges so left is before right and top is before bottom.' : 'Choose a JPEG or PNG photo.')
      return
    }
    const fields = new FormData(event.currentTarget)
    const value = (name: string) => String(fields.get(name) ?? '')
    const knownTime = value('date') + 'T' + value('time') + '+09:00'
    if (!(Date.parse(knownTime) < Date.now())) {
      setError('Enter a last-known time in the past (KST).')
      return
    }
    const endTime = value('end_date') + 'T' + value('end_time') + '+09:00'
    if (!(Date.parse(endTime) > Date.parse(knownTime)) || Date.parse(endTime) > Date.now()) {
      setError('Search end must be after the last-known time and no later than now (KST).')
      return
    }
    if (period && (Date.parse(knownTime) < Date.parse(period.start) || Date.parse(endTime) > Date.parse(period.end))) {
      setError('Choose times within the selected recording.')
      return
    }
    setBusy(true)
    try {
      await submit({
        title: value('title'), camera: value('camera'), notes: value('notes'), known: knownTime, end: endTime,
        photo: { src, rotation, crop },
      })
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Please try again.')
    } finally {
      setBusy(false)
    }
  }

  return <form className="intake-grid ops-intake" onSubmit={create}>
    <section className="panel form intake-card">
      <header className="ops-panel-header"><span className="ops-panel-icon"><ImagePlus size={18}/></span><div><h2>Reference photo</h2><p>Choose a photo from your files</p></div></header>
      <div className="intake-fields">
      <label className="file-field"><input type="file" aria-label="Reference photo" disabled={busy} accept="image/jpeg,image/png,.jpg,.jpeg,.png" onChange={(e) => readFile(e.target.files?.[0])}/></label>
      {fileError && <p className="notice error" role="alert">{fileError}</p>}
      {src && <>
        <p className="muted">Drag on the photo to select the person. Drag inside the box to move it, or a corner to resize it. You can also enter the crop edges below.</p>
        <CropEditor crop={crop} change={setCrop} disabled={busy}>
          <PhotoCanvas src={src} crop={fullCrop} rotation={rotation} className="crop-source" name="Full reference photo"/>
        </CropEditor>
        <label>Rotation<select disabled={busy} value={rotation} onChange={(e) => { setRotation(Number(e.target.value)); setCrop(fullCrop) }}>
          {[0, 90, 180, 270].map((value) => <option key={value} value={value}>{value}°</option>)}
        </select></label>
        <fieldset className="crop" disabled={busy}><legend>Crop (%)</legend>
          {['Left', 'Top', 'Right', 'Bottom'].map((side, index) => <label key={side}>{side}
            <input type="number" min={0} max={100} value={crop[index]} onChange={(event) => {
              const value = Number(event.target.value)
              setCrop((previous) => previous.map((part, current) => current === index ? value : part))
            }}/></label>)}
        </fieldset>
        <div className="crop-result"><span>Photo used for the search</span>
          <PhotoCanvas src={src} crop={crop} rotation={rotation} className="reference-preview" name="Cropped reference photo preview"/>
        </div>
        {crop !== fullCrop && <button type="button" className="secondary" disabled={busy} onClick={() => setCrop(fullCrop)}>Use full photo</button>}
      </>}
      </div>
    </section>
    <section className="panel form intake-card">
      <header className="ops-panel-header"><span className="ops-panel-icon"><FolderKanban size={18}/></span><div><h2>Case information</h2><p>Record the last known sighting</p></div></header>
      <div className="intake-fields">
      <label>Case title<input name="title" maxLength={120} pattern=".*\S.*" title="Enter a title" placeholder="For example, Woman in red dress" required disabled={busy}/></label>
      <p className="muted">Shown in the case list and report. Avoid using a full name.</p>
      <label>Last-known camera or zone<select key={locationKey} name="camera" required disabled={busy}>{Object.entries(locations).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></label>
      <div className="field-row" key={locationKey + '-known'}>
        <label>Last-known date<input type="date" name="date" defaultValue={known.date} required disabled={busy}/></label>
        <label>Last-known time<input type="time" step="1" name="time" defaultValue={known.time} required disabled={busy}/></label>
      </div>
      <div className="field-row" key={locationKey + '-end'}>
        <label>Search end date<input type="date" name="end_date" defaultValue={end.date} required disabled={busy}/></label>
        <label>Search end time<input type="time" step="1" name="end_time" defaultValue={end.time} required disabled={busy}/></label>
      </div>
      <p className="muted">All times are Asia/Seoul (KST). For recorded footage, choose an end within the available recording.</p>
      {error && <p className="notice error" role="alert">{error}</p>}
      {!Object.keys(locations).length && <p className="notice error" role="alert">Configure site cameras or zones to create a connected case.</p>}
      </div>
      <footer className="intake-actions"><button type="submit" className="primary" disabled={busy || reading || !Object.keys(locations).length}><Plus size={16}/>{busy ? 'Uploading and creating…' : 'Create case'}</button></footer>
    </section>
  </form>
}
