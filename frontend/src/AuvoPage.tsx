import { AlertTriangle, ExternalLink, FileDown, FileSpreadsheet, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { ApiError, syncAuvo, usePoll } from './api'
import type { AuvoStatus, AuvoTask, AuvoTasks } from './api'
import { dateTime } from './format'

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const daysAgo = (n: number) => { const d = new Date(); d.setDate(d.getDate() - n); return iso(d) }
const PERIODS = [{ d: 7, label: '7 dias' }, { d: 30, label: '30 dias' }, { d: 90, label: '90 dias' }]
// "2026-11-24T07:43:34" -> "24/11/2026 07:43"
const br = (v: string) => (v ? `${v.slice(8, 10)}/${v.slice(5, 7)}/${v.slice(0, 4)} ${v.slice(11, 16)}`.trim() : '—')

function LongText({ text, max = 160 }: { text: string; max?: number }) {
  const [open, setOpen] = useState(false)
  if (!text) return <span className="muted">—</span>
  if (text.length <= max) return <span className="pre">{text}</span>
  return (
    <span className="pre">
      {open ? text : `${text.slice(0, max).trimEnd()}…`}{' '}
      <button className="btn link" onClick={() => setOpen(!open)}>{open ? 'menos' : 'ver tudo'}</button>
    </span>
  )
}

/** Relatório de tarefas do Auvo: as colunas que o gestor usa, com filtros e exportação. */
export function AuvoPage() {
  const [start, setStart] = useState(daysAgo(30))
  const [end, setEnd] = useState(iso(new Date()))
  const [responsible, setResponsible] = useState('')
  const [customer, setCustomer] = useState('')
  const [taskType, setTaskType] = useState('')
  const [text, setText] = useState('')
  const [syncing, setSyncing] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)

  const status = usePoll<AuvoStatus>('/api/auvo/status', 30000)
  const enabled = status.data?.enabled === true
  const qs = new URLSearchParams({ start, end, responsible, customer, task_type: taskType, q: text }).toString()
  const { data, error, reload } = usePoll<AuvoTasks>(enabled ? `/api/auvo/tasks?${qs}` : null, 60000)
  const tasks: AuvoTask[] = data?.tasks ?? []
  const counts = {
    report: tasks.filter((t) => t.report).length,
    pendency: tasks.filter((t) => t.pendency).length,
  }

  const setPeriod = (d: number) => { setStart(daysAgo(d)); setEnd(iso(new Date())) }
  const sync = async () => {
    setSyncing(true); setMsg(null)
    try {
      const r = await syncAuvo()
      setMsg({ ok: true, text: `${r.tasks} tarefas atualizadas.` })
      status.reload(); reload()
    } catch (e) {
      setMsg({ ok: false, text: e instanceof ApiError ? e.message : String(e) })
    } finally {
      setSyncing(false)
    }
  }
  // Baixa pelo fetch para mostrar o erro do servidor na tela (um <a download> só falha calado no navegador).
  const download = async (format: 'xlsx' | 'csv') => {
    setMsg(null)
    try {
      const res = await fetch(`/api/auvo/export?format=${format}&${qs}`)
      if (!res.ok) {
        const body = await res.json().catch(() => null)
        throw new Error(typeof body?.detail === 'string' ? body.detail : `O servidor respondeu ${res.status}`)
      }
      const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') ?? '')?.[1] ?? `tarefas_auvo.${format}`
      const url = URL.createObjectURL(await res.blob())
      const a = document.createElement('a')
      a.href = url; a.download = name; a.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 10000)
    } catch (e) {
      setMsg({ ok: false, text: `Não consegui baixar o arquivo: ${e instanceof Error ? e.message : String(e)}` })
    }
  }
  const select = (label: string, value: string, set: (v: string) => void, opts: string[] = []) => (
    <label className="field inline">
      <span>{label}</span>
      <select value={value} onChange={(e) => set(e.target.value)}>
        <option value="">Todos</option>
        {opts.map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    </label>
  )

  if (status.data && !enabled) {
    return (
      <div className="stack">
        <div className="page-head"><div><h2>Tarefas Auvo</h2></div></div>
        <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>{status.data.message}</p></div>
      </div>
    )
  }

  const st = status.data
  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h2>Tarefas Auvo</h2>
          <p>Relatório de tarefas dos técnicos, puxado do Auvo: data, tipo, responsável, cliente, orientação, relato e pendências.
            Atualiza sozinho de hora em hora.</p>
        </div>
        <span className="spacer" />
        <span className="muted small">
          {st?.running || syncing ? 'Sincronizando…'
            : st?.last_sync ? `Última sincronização: ${dateTime(st.last_sync)} · ${st.tasks} tarefas guardadas` : 'Ainda não sincronizou'}
        </span>
        <button className="btn" onClick={sync} disabled={syncing}><RefreshCw size={14} aria-hidden="true" />Sincronizar agora</button>
      </div>

      {msg && <div className={msg.ok ? 'banner info' : 'banner error'} role={msg.ok ? 'status' : 'alert'}><p>{msg.text}</p></div>}
      {st?.last_error && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>Última tentativa falhou: {st.last_error}</p></div>}
      {error && !data && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>Não consegui carregar as tarefas. {error}</p></div>}

      <section className="panel">
        <div className="toolbar">
          <div className="seg" role="group" aria-label="Período rápido">
            {PERIODS.map((p) => <button key={p.d} className="btn" onClick={() => setPeriod(p.d)}>{p.label}</button>)}
          </div>
          <label className="field inline"><span>De</span><input type="date" value={start} max={end} onChange={(e) => setStart(e.target.value)} /></label>
          <label className="field inline"><span>Até</span><input type="date" value={end} min={start} onChange={(e) => setEnd(e.target.value)} /></label>
          {select('Responsável', responsible, setResponsible, data?.options.responsible)}
          {select('Tipo', taskType, setTaskType, data?.options.task_type)}
          {select('Cliente', customer, setCustomer, data?.options.customer)}
          <label className="field inline"><span>Buscar no texto</span>
            <input type="search" value={text} placeholder="ex.: bomba, JM 328" onChange={(e) => setText(e.target.value)} />
          </label>
        </div>
        <div className="panel-head">
          <h3>{tasks.length} tarefas</h3>
          <span className="note">{counts.report} com relato · {counts.pendency} com pendência</span>
          <span className="right form-actions">
            <button className="btn primary" onClick={() => download('xlsx')}><FileSpreadsheet size={14} aria-hidden="true" />Baixar Excel</button>
            <button className="btn" onClick={() => download('csv')}><FileDown size={14} aria-hidden="true" />CSV</button>
          </span>
        </div>
        {data && tasks.length === 0 && <p className="muted" style={{ margin: 0 }}>Nenhuma tarefa nesse período com esses filtros.</p>}
        {tasks.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th scope="col">Data</th><th scope="col">Tipo</th><th scope="col">Responsável</th><th scope="col">Cliente</th>
                  <th scope="col">Orientação</th><th scope="col">Relato</th><th scope="col">Pendências</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((t) => (
                  <tr key={t.task_id}>
                    <td className="num" style={{ whiteSpace: 'nowrap' }}>
                      {br(t.task_date)}
                      <div className="muted small">cad. {br(t.creation_date)}</div>
                      {t.task_url && <a className="small" href={t.task_url} target="_blank" rel="noreferrer">#{t.task_id} <ExternalLink size={11} aria-hidden="true" /></a>}
                    </td>
                    <td>{t.task_type}</td>
                    <td>{t.responsible}</td>
                    <td>{t.customer}</td>
                    <td><LongText text={t.orientation} max={80} /></td>
                    <td style={{ minWidth: 280 }}><LongText text={t.report} /></td>
                    <td><LongText text={t.pendency} max={80} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
