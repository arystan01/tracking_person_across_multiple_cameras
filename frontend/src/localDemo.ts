import { useEffect, useState } from 'react'
import { z } from 'zod'

// Served only by `python -m tests.support.local_dashboard`. The real dashboard server does not have
// this address, so everything that depends on it stays hidden there.
const path = '/dashboard-api/local-demo'
const schema = z.object({
  username: z.string(), password: z.string(), site_id: z.string(), starts_at: z.string(), ends_at: z.string(),
  recordings: z.array(z.object({ camera_id: z.string(), video: z.string().startsWith(path), poster: z.string().startsWith(path) })),
})
export type LocalDemo = z.infer<typeof schema>

export function useLocalDemo() {
  const [demo, setDemo] = useState<LocalDemo>()
  useEffect(() => {
    const abort = new AbortController()
    void (async () => {
      const response = await fetch(path, { signal: abort.signal, cache: 'no-store' })
      const parsed = response.ok ? schema.safeParse(await response.json()) : undefined
      if (parsed?.success && !abort.signal.aborted) setDemo(parsed.data)
    })().catch(() => {})
    return () => abort.abort()
  }, [])
  return demo
}

export async function createDemoCase() {
  const response = await fetch(path + '/cases', { method: 'POST', headers: { 'X-Local-Demo': '1' } })
  if (!response.ok) throw new Error('The demo case could not be created.')
  return z.object({ case_id: z.string() }).parse(await response.json()).case_id
}
