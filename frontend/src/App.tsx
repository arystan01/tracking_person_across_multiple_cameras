import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Activity, Aperture, Bell, Camera, Check, ChevronsUpDown, CircleHelp, Crosshair, FileText, FolderKanban, LayoutGrid, LogOut, Plus, Radio, RefreshCw, ShieldCheck, Users } from 'lucide-react'
import { allowed, withSavedCandidates, Controls, ControlsError, type Candidate, type CaseDetail, type CaseSummary, type CaseView, type Command, type Decision, type Session, type SiteCatalog } from './controls'
import { Accounts } from './Accounts'
import { Audit } from './Audit'
import { CaseIntake, preparePhoto } from './CaseIntake'
import { CaseCommandDialog, commandLabels } from './CaseCommandDialog'
import { CaseGovernance } from './CaseGovernance'
import { CaseDetails } from './CaseDetails'
import { caseName, CaseList } from './CaseList'
import { CaseReport } from './CaseReport'
import { createDemoCase, useLocalDemo, type LocalDemo } from './localDemo'
import { SearchStages } from './SearchStages'
import { SignIn, SignInLayout } from './SignIn'
import { CandidateDialog, CaseProgress, CaseVideo, dateTime, label, Modal, pendingReview, ReviewQueue, time, Workspace } from './Workspace'

type Screen = 'monitoring' | 'cases' | 'accounts' | 'audit'
const screenLabels: Record<Screen, string> = { monitoring: 'Monitoring', cases: 'Cases', accounts: 'Accounts', audit: 'Security audit' }
const operationError = (error: unknown) => error instanceof Error ? error.message : 'Something went wrong. Try again.'

function PasswordChange({ client, done, signOut }: { client: Controls; done: () => void; signOut: () => void }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = event.currentTarget
    const fields = new FormData(form)
    form.reset()
    setBusy(true)
    setError('')
    try {
      await client.changePassword(String(fields.get('password')), String(fields.get('new_password')))
      done()
    } catch (failure) {
      setError(operationError(failure))
    } finally {
      setBusy(false)
    }
  }
  return <SignInLayout title="Change temporary password" description="Set a new password of at least 12 characters, then sign in again.">
    <form className="form password-change-form" onSubmit={submit} aria-busy={busy}>
      <label>Current password<input name="password" type="password" autoComplete="current-password" disabled={busy} required/></label>
      <label>New password<input name="new_password" type="password" autoComplete="new-password" minLength={12} maxLength={1024} disabled={busy} required/></label>
      {error && <p role="alert" className="notice error">{error}</p>}
      <div className="dialog-actions">
        <button className="secondary" disabled={busy} type="button" onClick={signOut}>Sign out</button>
        <button className="primary" disabled={busy} type="submit">{busy ? 'Changing…' : 'Change password'}</button>
      </div>
    </form>
  </SignInLayout>
}

function NewCase({ close, client, sites, demo, created }: {
  close: () => void
  client: Controls
  sites: SiteCatalog[]
  demo?: LocalDemo
  created: (view: CaseView) => void
}) {
  const [busy, setBusy] = useState(false)
  const [caseId] = useState(() => 'case-' + crypto.randomUUID())
  const [siteKey, setSiteKey] = useState(() => sites.length ? sites[0].site_id + '@' + sites[0].site_version : '')
  const [profile, setProfile] = useState<'ADULT' | 'CHILD' | 'ELDERLY'>('ADULT')
  const upload = useRef<{ src: string; edits: string; file: File }>(undefined)
  const site = sites.find((item) => item.site_id + '@' + item.site_version === siteKey)
  const locations = Object.fromEntries([
    ...(site?.cameras ?? []).map((item) => [item.camera_id, item.display_name === item.camera_id ? item.camera_id : item.camera_id + ' · ' + item.display_name]),
    ...(site?.zones ?? []).map((zone) => ['zone:' + zone, 'Zone · ' + zone]),
  ])

  return <Modal title="New case" className="intake-dialog" close={() => { if (!busy) close() }}>
    <div className="field-row site-profile-fields">
      <label>Site and version<select value={siteKey} disabled={busy} onChange={(event) => setSiteKey(event.target.value)}>
        {sites.map((item) => <option key={item.site_id + '@' + item.site_version} value={item.site_id + '@' + item.site_version}>{item.display_name} · {item.site_version}</option>)}
      </select></label>
      <label>Target profile<select value={profile} disabled={busy} onChange={(event) => setProfile(event.target.value as typeof profile)}>
        <option value="ADULT">Adult</option><option value="CHILD">Child</option><option value="ELDERLY">Elderly</option>
      </select></label>
    </div>
    <CaseIntake locations={locations} locationKey={siteKey}
      period={site?.recording_window ?? (demo && { start: demo.starts_at, end: demo.ends_at })} submit={async ({ title, camera, known, end, photo }) => {
      if (!photo || !site) return
      setBusy(true)
      try {
        const edits = JSON.stringify([photo.rotation, photo.crop])
        if (upload.current?.src !== photo.src || upload.current.edits !== edits) {
          upload.current = { src: photo.src, edits, file: await preparePhoto(photo) }
        }
        const reference_upload_id = await client.stageReference(caseId, upload.current.file)
        const start = new Date(known).toISOString()
        created(await client.create({
          case_id: caseId, target_id: title.trim(), site_id: site.site_id, site_version: site.site_version,
          reference_upload_id,
          last_known: camera.startsWith('zone:') ? { zone_id: camera.slice(5), time: start } : { camera_id: camera, time: start },
          window: { start, end: new Date(end).toISOString() }, profile,
        }))
      } finally {
        setBusy(false)
      }
    }}/>
  </Modal>
}

export function App() {
  const [session, setSession] = useState<Session>()
  const demo = useLocalDemo()
  const [restoring, setRestoring] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const clearSession = useCallback((message: string, expired = false) => {
    setSession(undefined)
    setError(expired ? message : '')
    setNotice(expired ? '' : message)
  }, [])

  const client = useMemo(() => {
    if (!session) return undefined
    return new Controls(session.csrf_token, () => clearSession('Your session expired. Sign in to continue.', true))
  }, [session, clearSession])

  useEffect(() => {
    new Controls().session().then(setSession).catch(() => {}).finally(() => setRestoring(false))
  }, [])

  async function signIn(username: string, password: string) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      setSession(await new Controls().login(username.trim(), password))
    } catch (failure) {
      setError(operationError(failure))
    } finally {
      setBusy(false)
    }
  }

  async function signOut() {
    if (!session || !client || busy) return
    setBusy(true)
    try {
      await client.logout()
      clearSession('')
      setNotice('Signed out.')
    } catch (failure) {
      if (failure instanceof ControlsError && failure.status === 401) setNotice('Signed out.')
      else setError('Signed out of this dashboard. Controls could not confirm that the session ended.')
    } finally {
      setBusy(false)
    }
  }

  if (restoring) return <SignInLayout title="Restoring session" description="Connecting to JAVES-AI…"><p role="status">Please wait.</p></SignInLayout>
  if (!session || !client) return <SignIn demo={demo} signIn={signIn} busy={busy} error={error} notice={notice}/>
  if (session.user.must_change_password) return <PasswordChange client={client} signOut={signOut}
    done={() => clearSession('Password changed. Sign in with your new password.')}/>
  return <ConnectedWorkspace demo={demo} user={session.user} client={client} signOut={signOut} expiresAt={session.expires_at}/>
}

function ConnectedWorkspace({ demo, user, client, signOut, expiresAt }: { demo?: LocalDemo; user: Session['user']; client: Controls; signOut: () => void; expiresAt: string }) {
  const canRead = allowed(user, 'case.read')
  const canManageAccounts = user.role === 'ROOT' && allowed(user, 'user.read')
  const canReadAudit = allowed(user, 'audit.read')
  const [screen, setScreen] = useState<Screen>(canRead ? 'cases' : canManageAccounts ? 'accounts' : canReadAudit ? 'audit' : 'monitoring')
  const [cases, setCases] = useState<CaseSummary[]>([])
  const [sites, setSites] = useState<SiteCatalog[]>([])
  const [caseId, setCaseId] = useState<string>()
  const [storedView, setView] = useState<CaseView>()
  const active = useMemo(() => storedView && withSavedCandidates(storedView), [storedView])
  const [detail, setDetail] = useState<CaseDetail>()
  const [dialog, setDialog] = useState<'create' | 'help' | 'report' | Command>()
  const [picked, setPicked] = useState<string>()
  const [reportNotes, setReportNotes] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState('')
  const [connectionError, setConnectionError] = useState('')
  const [caseListError, setCaseListError] = useState('')
  const [status, setStatus] = useState('')
  const [cycle, setCycle] = useState(0)
  const [refresh, setRefresh] = useState(0)
  const lifecycle = active?.lifecycle
  const selected = cases.find((item) => item.case_id === caseId)
  const pickedCandidate = active?.candidates.find((item) => item.candidate_id === picked)

  useEffect(() => {
    if (!canRead) return
    const abort = new AbortController()
    setCaseListError('')
    client.cases(abort.signal).then(setCases).catch((error: unknown) => {
      if (!abort.signal.aborted) setCaseListError(operationError(error))
    })
    return () => abort.abort()
  }, [client, canRead, refresh])

  useEffect(() => {
    if (!allowed(user, 'case.create')) return
    const abort = new AbortController()
    client.sites(abort.signal).then(setSites).catch((error: unknown) => {
      if (!abort.signal.aborted) setCaseListError(operationError(error))
    })
    return () => abort.abort()
  }, [client, user])

  const acceptView = useCallback((next: CaseView) => {
    setView((prev) => {
      if (!prev || prev.case_id !== next.case_id) return next
      return next.revision >= prev.revision && next.route_revision >= prev.route_revision ? next : prev
    })
  }, [])

  useEffect(() => {
    if (!canRead || !caseId || screen !== 'monitoring') return
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const next = await client.view(caseId!, abort.signal)
        if (!abort.signal.aborted) {
          acceptView(next); setConnectionError(''); setCycle((value) => value + 1)
        }
      } catch (error) {
        if (!abort.signal.aborted) setConnectionError(operationError(error))
      } finally {
        if (!abort.signal.aborted) timer = setTimeout(poll, 5000)
      }
    }
    void poll()
    return () => { abort.abort(); clearTimeout(timer) }
  }, [client, caseId, screen, canRead, refresh, acceptView])

  useEffect(() => {
    if (!canRead || !caseId || screen !== 'monitoring') return
    const abort = new AbortController()
    client.detail(caseId, abort.signal).then((next) => { if (!abort.signal.aborted) setDetail(next) }).catch(() => {})
    return () => abort.abort()
    // Closing or exporting a case sets its deletion date, so reload when the lifecycle changes.
  }, [client, caseId, screen, canRead, refresh, lifecycle])

  function openCase(id: string) {
    if (caseId !== id) { setView(undefined); setDetail(undefined); setPicked(undefined) }
    setCaseId(id); setConnectionError(''); setStatus(''); setScreen('monitoring')
  }

  const pickCandidate = (candidate: Candidate) => { setPicked(candidate.candidate_id); setActionError('') }

  function openDialog(next: typeof dialog) {
    setActionError('')
    setDialog(next)
  }

  async function decide(decision: Decision) {
    if (!active || !pickedCandidate || busy) return
    setBusy(true); setActionError('')
    try {
      acceptView(await client.decide(active.case_id, pickedCandidate, decision))
      setStatus('Decision submitted to Controls.')
      setRefresh((value) => value + 1)
      setPicked(undefined)
    } catch (error) {
      setActionError(operationError(error))
    } finally { setBusy(false) }
  }

  async function command(action: Command) {
    if (!active || busy) return
    setBusy(true); setActionError('')
    try {
      const next = await client.command(active.case_id, action)
      if (action === 'DELETE') {
        setCaseId(undefined); setView(undefined); setScreen('cases')
      } else {
        acceptView(next)
      }
      setRefresh((value) => value + 1)
      setStatus(commandLabels[action] + ' submitted.')
      setDialog(undefined)
    } catch (error) {
      setActionError(operationError(error))
    } finally { setBusy(false) }
  }

  async function addDemoCase() {
    if (busy) return
    setBusy(true); setCaseListError('')
    try {
      openCase(await createDemoCase())
      setRefresh((value) => value + 1)
    } catch (error) { setCaseListError(operationError(error)) }
    finally { setBusy(false) }
  }

  const retained = ['CLOSED', 'EXPORTING', 'SAVED'].includes(lifecycle ?? '')
  const confirmedClips = retained ? (active?.clips ?? []).filter((clip) => clip.state === 'CONFIRMED') : []
  const coverageIssues = active ? active.unobserved_windows.length + active.errors.length : 0
  const actions: Command[] = []
  if (allowed(user, 'case.close') && (lifecycle === 'PREPARING' || lifecycle === 'SEARCHING')) actions.push('CLOSE')
  if (allowed(user, 'case.export') && ['CLOSED', 'SAVED'].includes(lifecycle ?? '')) actions.push('EXPORT')
  if (allowed(user, 'case.delete') && ['CLOSED', 'SAVED', 'FAILED'].includes(lifecycle ?? '')) actions.push('DELETE')
  const canReview = allowed(user, 'case.review') && ['SEARCHING', 'CLOSED'].includes(lifecycle ?? '')

  return <div className="app-shell trace-console">
    <a href="#main" className="skip">Skip to workspace</a>
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark"><Aperture size={24}/></span><span><strong>TRACE</strong><small>OPERATIONS</small></span></div>
      <div className="workspace-id"><span className="site-mark"><ShieldCheck size={17}/></span><span><strong>{selected?.site_id ?? 'JAVES-AI'}</strong><small>Connected workspace</small></span><ChevronsUpDown size={14}/></div>
      <nav aria-label="Workspace navigation">
        <span className="nav-label">Workspace</span>
        {canRead && <>
          <button aria-current={screen === 'monitoring' ? 'page' : undefined} onClick={() => setScreen('monitoring')}><LayoutGrid size={18}/> Monitoring</button>
          <button aria-current={screen === 'cases' ? 'page' : undefined} onClick={() => setScreen('cases')}><FolderKanban size={18}/> Cases</button>
        </>}
        {canManageAccounts && <button aria-current={screen === 'accounts' ? 'page' : undefined} onClick={() => setScreen('accounts')}><Users size={18}/> Accounts</button>}
        {canReadAudit && <button aria-current={screen === 'audit' ? 'page' : undefined} onClick={() => setScreen('audit')}><ShieldCheck size={18}/> Security audit</button>}
      </nav>
      <div className="sidebar-bottom">
        <button className="help" onClick={() => openDialog('help')}><CircleHelp size={17}/> Workspace help</button>
        <div className="profile"><span className="avatar">{user.username.slice(0, 2).toUpperCase()}</span><span><strong>{user.username}</strong><small>{label(user.role)}</small></span>
          <button className="icon-button" aria-label="Sign out" disabled={busy} onClick={signOut}><LogOut size={17}/></button>
        </div>
      </div>
    </aside>
    <main id="main" className="main">
      <header className="topbar"><div className="breadcrumb"><span>Workspace</span><span>/</span><strong>{canRead || canManageAccounts || canReadAudit ? screenLabels[screen] : 'Access'}</strong></div>
        <div className="topbar-actions">
          <span className="mode-pill connected"><i className="dot"/>Session expires {time(expiresAt)}</span>
          {(canRead || canManageAccounts || canReadAudit) && <button className="icon-button" aria-label="Refresh workspace" onClick={() => setRefresh((value) => value + 1)}><RefreshCw size={17}/></button>}
        </div>
      </header>
      <div className="content">
        {screen === 'monitoring' && connectionError && <p className="notice error" role="alert">{connectionError}</p>}
        {screen !== 'accounts' && status && <p className="notice success" role="status"><Check size={16}/>{status}</p>}
        {screen === 'accounts' && canManageAccounts ? <Accounts client={client} permissions={user.permissions} refresh={refresh}/>
        : screen === 'audit' && canReadAudit ? <Audit client={client} refresh={refresh}/>
        : !canRead ? <div className="panel empty"><h1>Dashboard access required</h1><p className="muted">This account does not have permission to view cases.</p></div>
        : screen === 'cases' ? <>
          <div className="page-head"><div><h1>Search cases</h1><p>Open a case to view its route, camera frames and candidates.</p></div>
            {allowed(user, 'case.create') && <button className="primary" disabled={!sites.length} onClick={() => openDialog('create')}><Plus size={16}/> New case</button>}</div>
          <div className={demo ? 'ops-find-grid' : undefined}>
            <CaseList cases={cases} sites={sites} error={caseListError} open={openCase}/>
            {demo && allowed(user, 'case.create') && <section className="panel ops-sample-card">
              <img src={demo.recordings[1]?.poster} alt=""/>
              <div><div><h2>Demo case</h2><p>Explore the warehouse search workflow.</p></div>
                <button className="secondary" disabled={busy} onClick={() => void addDemoCase()}><Plus size={16}/> {busy ? 'Creating…' : 'Create demo case'}</button></div>
            </section>}
          </div>
        </> : active ? <>
          <div className="page-head">
            <div><div className="case-kicker"><Crosshair size={15}/>{active.case_id}<span className="tag">{label(active.lifecycle)}</span></div>
              <h1>{selected ? caseName(selected) : 'Case monitoring'}</h1><p>{selected?.site_id ?? active.case_id}
                {detail && ' · ' + label(detail.profile) + ' · last known ' + (detail.last_known.camera_id ?? detail.last_known.zone_id ?? 'unknown') + ' at ' + dateTime(detail.last_known.time) + ' KST'}</p></div>
            <div className="head-actions">
              <button className="secondary" onClick={() => setScreen('cases')}><FolderKanban size={16}/> All cases</button>
              {!['DELETE_REQUESTED', 'DELETED'].includes(active.lifecycle) && <button className="secondary" onClick={() => openDialog('report')}><FileText size={16}/> Case report</button>}
              {actions.length > 0 && <select className="secondary" aria-label="Case actions" value="" onChange={(event) => openDialog(event.target.value as Command)}>
                <option value="" disabled>Case actions</option>{actions.map((action) => <option key={action} value={action}>{commandLabels[action]}</option>)}
              </select>}
            </div>
          </div>
          <SearchStages key={'stages-' + active.case_id} mode={active.mode} lifecycle={active.lifecycle} done={active.done} processingStatus={active.search_progress.processing_status}/>
          <div className="case-strip">
            <div><span className="strip-icon lime"><Radio size={17}/></span><span><small>Search mode</small><strong>{label(active.mode ?? active.lifecycle)}</strong></span></div>
            <div><span className="strip-icon teal"><Camera size={17}/></span><span><small>{active.lifecycle === 'SAVED' ? 'Kept candidates' : 'Candidates'}</small><strong>{active.candidates.length}</strong></span></div>
            <div><span className="strip-icon purple"><Crosshair size={17}/></span><span><small>Unreviewed</small><strong>{active.candidates.filter(pendingReview).length}</strong></span></div>
            <div><span className="strip-icon lime"><Check size={17}/></span><span><small>Confirmed</small><strong>{active.candidates.filter((item) => item.decision_state === 'CONFIRMED').length}</strong></span></div>
            <div><span className="strip-icon amber"><Bell size={17}/></span><span><small>Coverage issues</small><strong>{coverageIssues
              ? <button className="link-button" onClick={() => document.getElementById('progress-title')?.scrollIntoView({ block: 'center' })}>{coverageIssues} · Review</button> : 'None'}</strong></span></div>
          </div>
          <div className="operations">
            <Workspace key={'workspace-' + active.case_id} demo={demo?.site_id === selected?.site_id ? demo : undefined} view={active} client={client} cycle={cycle} onPick={pickCandidate}
              busy={busy} requestExport={actions.includes('EXPORT') ? () => openDialog('EXPORT') : undefined}/>
            <ReviewQueue key={'queue-' + active.case_id} view={active} client={client} onPick={pickCandidate}/>
          </div>
          {detail?.case_id === active.case_id && <CaseDetails key={'details-' + active.case_id} client={client} detail={detail} title={caseName(detail)}
            siteName={sites.find((site) => site.site_id === detail.site_id && site.site_version === detail.site_version)?.display_name}/>}
          <CaseProgress view={active}/>
          <CaseGovernance key={'governance-' + active.case_id} client={client} view={active} detail={detail} canReview={canReview} refreshKey={refresh}
            canLegalHold={allowed(user, 'case.legal_hold.manage')} onView={acceptView}
            refresh={() => setRefresh((value) => value + 1)}/>
          {(confirmedClips.length > 0 || active.export?.status || active.lifecycle === 'CLOSED') && <section className="panel case-export" aria-labelledby="case-export-heading">
            <h2 id="case-export-heading">Case recordings</h2>
            {!active.export?.status && <p className="muted">Merged video is generated on request from confirmed clips in route order. Closing a search does not generate an export.</p>}
            {!confirmedClips.length && <p className="muted">No confirmed clips yet. Confirm the correct candidates and wait for clip processing and route recalculation.</p>}
            {actions.includes('EXPORT') && <button className="secondary" disabled={busy || !confirmedClips.length} onClick={() => openDialog('EXPORT')}>Generate merged video</button>}
            {confirmedClips.map((clip) => {
              const title = [clip.camera_id ?? 'Confirmed clip', clip.t_start && dateTime(clip.t_start) + ' KST'].filter(Boolean).join(' · ')
              return clip.status === 'READY' && clip.url
                ? <CaseVideo key={clip.clip_id} client={client} path={clip.url} title={title}/>
                : <p key={clip.clip_id}>{title} · {label(clip.status)}</p>
            })}
            {active.export?.status === 'READY' && active.export.url
              ? <CaseVideo key={active.export.export_request_id} client={client} path={active.export.url} title="Play merged clip" download={active.case_id + '.mp4'}/>
              : active.export?.status && <p className="muted">Merged clip · {label(active.export.status)}
                {active.export.error_code && ' · ' + label(active.export.error_code)}</p>}
          </section>}
        </> : <div className="panel empty"><Activity size={30}/><h1>{caseId ? 'Loading case' : 'Select a search case'}</h1><p className="muted">{caseId ? caseId : 'Choose a case from the workspace to begin monitoring.'}</p>
          <button className="secondary" onClick={() => setScreen('cases')}><FolderKanban size={16}/> Browse cases</button></div>}
      </div>
    </main>
    {dialog === 'create' && allowed(user, 'case.create') && <NewCase client={client} sites={sites} demo={demo}
      close={() => openDialog(undefined)} created={(created) => {
        openCase(created.case_id)
        acceptView(created)
        setDialog(undefined)
        setRefresh((value) => value + 1)
      }}/>}
    {dialog === 'help' && <Modal title="Workspace help" close={() => openDialog(undefined)}><p className="muted">Open a case to review sightings, its route and available recordings. Your JAVES-AI account controls which actions you can take.</p></Modal>}
    {active && dialog === 'report' && <CaseReport client={client} view={active} detail={detail} target={selected && caseName(selected)}
      notes={reportNotes[active.case_id] ?? ''} setNotes={(notes) => setReportNotes((previous) => ({ ...previous, [active.case_id]: notes }))}
      canReadDecisions={allowed(user, 'case.review')} close={() => openDialog(undefined)}/>}
    {active && dialog && dialog in commandLabels && <CaseCommandDialog key={active.case_id + dialog} action={dialog as Command} caseId={active.case_id}
      busy={busy} error={actionError} close={() => openDialog(undefined)} confirm={(action) => void command(action)}/>}
    {active && pickedCandidate && <CandidateDialog candidate={pickedCandidate} view={active} reference={detail?.reference_preview_url} client={client}
      clip={active.clips?.find((clip) => clip.clip_id === pickedCandidate.clip_id || clip.candidate_id === pickedCandidate.candidate_id)}
      close={() => setPicked(undefined)} submit={(decision) => void decide(decision)} canReview={canReview} busy={busy} error={actionError}/>}
  </div>
}
