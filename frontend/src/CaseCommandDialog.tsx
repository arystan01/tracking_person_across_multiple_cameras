import { useState } from 'react'
import { type Command } from './controls'
import { Modal } from './Workspace'

export const commandLabels: Record<Command, string> = { CLOSE: 'Close search', EXPORT: 'Request clip export', DELETE: 'Delete case' }

export function CaseCommandDialog({ action, caseId, busy, error, close, confirm }: {
  action: Command; caseId: string; busy: boolean; error: string; close: () => void; confirm: (action: Command) => void
}) {
  const [acknowledged, setAcknowledged] = useState(false)
  const deleting = action === 'DELETE'
  return <Modal title={commandLabels[action]} close={close}>
    <p className="muted">{deleting ? 'Permanently delete' : 'Apply this action to'} {caseId}?</p>
    {action === 'CLOSE' && <p className="notice">Closing stops the search and starts the retention period. Case data is deleted when that period ends. You can still review candidates until then, or until you export the case.</p>}
    {action === 'EXPORT' && <p className="notice">This assembles confirmed clips in route order and finalizes the case as Saved. Candidate decisions can no longer be changed after export. Complete your review first.</p>}
    {deleting && <div className="delete-scope">
      <p>This removes:</p>
      <ul><li>The reference photo and search data</li><li>All candidates and their images</li><li>The route and maps</li><li>All clips, including confirmed clips and the merged video</li></ul>
      <p>Audit records are kept. If a legal hold is active, deletion waits until it is released. Download any recording you need first.</p>
      <label className="check-row"><input type="checkbox" checked={acknowledged} disabled={busy} onChange={(event) => setAcknowledged(event.target.checked)}/>I understand this cannot be undone</label>
    </div>}
    {error && <p className="notice error" role="alert">{error}</p>}
    <div className="dialog-actions"><button className="secondary" disabled={busy} onClick={close}>Cancel</button>
      <button className={deleting ? 'danger' : 'primary'} disabled={busy || (deleting && !acknowledged)} onClick={() => confirm(action)}>{deleting ? 'Delete case' : 'Confirm'}</button></div>
  </Modal>
}
