import { AlertTriangle, ArrowDown, ArrowUp, CheckCircle2, Pause, Pencil, Play, Plus, Trash2, X } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { ApiError, deleteOrder, orderAction, saveOrder, usePoll } from './api'
import type { MachineList, Mold, Order } from './api'
import { dateTime, duration } from './format'

const STATUS: Record<Order['status'], string> = { fila: 'Na fila', andamento: 'Em andamento', pausada: 'Pausada', concluida: 'Concluída' }

/** Barra de progresso da ordem: produzido x planejado, com aviso quando passa da meta. */
export function OrderProgress({ o }: { o: Order }) {
  const pct = Math.min(100, o.progress)
  return (
    <div className="order-progress">
      <div className="order-nums">
        <b className="num">{o.produced.toLocaleString('pt-BR')}</b>
        <span className="muted"> de {o.planned.toLocaleString('pt-BR')} peças · {o.progress.toLocaleString('pt-BR')}%</span>
      </div>
      <div className={o.over > 0 ? 'pbar over' : 'pbar'} role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
        <span style={{ width: `${pct}%` }} />
      </div>
      <div className="small">
        {o.over > 0
          ? <span className="over-text"><AlertTriangle size={13} aria-hidden="true" /> Meta atingida: passou {o.over.toLocaleString('pt-BR')} peças. Conclua a ordem quando terminar.</span>
          : o.remaining === 0
            ? <span className="ok-text">Meta atingida.</span>
            : <span className="muted">Faltam {o.remaining.toLocaleString('pt-BR')} peças
              {o.status === 'andamento' && (o.eta_seconds != null
                ? ` · ~${duration(o.eta_seconds)} no ritmo atual (${o.rate_per_hour?.toLocaleString('pt-BR')} pç/h)`
                : ' · sem ritmo da última hora ainda')}</span>}
      </div>
    </div>
  )
}

/** Ordens de produção: fila por máquina, início manual e acompanhamento da meta. */
export function OrdersPage() {
  const [machine, setMachine] = useState('')
  const { data, error, reload } = usePoll<{ orders: Order[] }>(`/api/orders${machine ? `?machine_id=${machine}` : ''}`, 10000)
  const machines = usePoll<MachineList>('/api/machines', 60000).data
  const [editing, setEditing] = useState<Order | 'new' | null>(null)
  const [confirm, setConfirm] = useState<{ id: number; what: 'finish' | 'delete' } | null>(null)
  const [notice, setNotice] = useState<string[]>([])

  const act = async (f: () => Promise<unknown>) => {
    setNotice([]); setConfirm(null)
    try { await f(); reload() } catch (e) { setNotice(e instanceof ApiError ? e.messages : [String(e)]) }
  }
  const orders = data?.orders ?? []
  const active = orders.filter((o) => o.status === 'andamento' || o.status === 'pausada')
  const queue = orders.filter((o) => o.status === 'fila')
  const done = orders.filter((o) => o.status === 'concluida')
  const busy = new Set(active.map((o) => o.machine_id))

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h2>Ordens de produção</h2>
          <p>Cadastre a fila de cada máquina e inicie a ordem quando ela entrar em produção. As peças (ciclos × cavidades)
            contam para a ordem em andamento. O Monitor só avisa quando passa da meta: quem conclui a ordem é você.</p>
        </div>
        <span className="spacer" />
        <label className="field inline">
          <span className="sr-label">Máquina</span>
          <select value={machine} onChange={(e) => setMachine(e.target.value)}>
            <option value="">Todas as máquinas</option>
            {machines?.machines.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
          </select>
        </label>
        <button className="btn primary" onClick={() => { setEditing('new'); setNotice([]) }}><Plus size={16} aria-hidden="true" />Nova ordem</button>
      </div>

      {error && !data && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>Não consegui carregar as ordens. {error}</p></div>}
      {notice.length > 0 && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><div>{notice.map((n) => <p key={n}>{n}</p>)}</div></div>}

      <div className={`machines-layout${editing ? ' with-form' : ''}`}>
        <div className="stack">
          <section className="panel" aria-label="Em andamento">
            <div className="panel-head"><h3>Em andamento</h3></div>
            {data && active.length === 0 && <p className="muted" style={{ margin: 0 }}>Nenhuma ordem em andamento. Inicie uma da fila.</p>}
            <div className="order-cards">
              {active.map((o) => (
                <article key={o.id} className={`order-card ${o.status}`}>
                  <header>
                    <b>{o.code}</b><span className="muted">{o.product}</span><span className="spacer" />
                    <span className={o.status === 'pausada' ? 'chip warn' : 'chip'}>{STATUS[o.status]}</span>
                  </header>
                  <p className="small muted" style={{ margin: 0 }}>
                    {o.machine_name ?? `Máquina ${o.machine_id}`}{o.mold && ` · molde ${o.mold.code} (${o.mold.active_cavities} cav.)`}
                    {o.started_at && ` · início ${dateTime(o.started_at)}`}{o.due && ` · entrega ${dateTime(o.due)}`}
                  </p>
                  <OrderProgress o={o} />
                  <span className="form-actions">
                    {o.status === 'andamento'
                      ? <button className="btn" onClick={() => act(() => orderAction(o.id, 'pause'))}><Pause size={14} aria-hidden="true" />Pausar</button>
                      : <button className="btn" onClick={() => act(() => orderAction(o.id, 'resume'))}><Play size={14} aria-hidden="true" />Retomar</button>}
                    {confirm?.id === o.id && confirm.what === 'finish' ? (
                      <span className="confirm">
                        <button className="btn primary" onClick={() => act(() => orderAction(o.id, 'finish'))}>Concluir ordem {o.code}</button>
                        <button className="btn" onClick={() => setConfirm(null)}>Cancelar</button>
                      </span>
                    ) : (
                      <button className="btn" onClick={() => setConfirm({ id: o.id, what: 'finish' })}><CheckCircle2 size={14} aria-hidden="true" />Concluir</button>
                    )}
                    <button className="btn link" onClick={() => setEditing(o)}><Pencil size={13} aria-hidden="true" />Editar</button>
                  </span>
                </article>
              ))}
            </div>
          </section>

          <section className="panel" aria-label="Fila">
            <div className="panel-head"><h3>Fila ({queue.length})</h3></div>
            {data && queue.length === 0 && <p className="muted" style={{ margin: 0 }}>Nenhuma ordem na fila.</p>}
            {queue.length > 0 && (
              <div className="table-wrap">
                <table>
                  <thead><tr><th scope="col">Ordem</th><th scope="col">Produto</th><th scope="col">Máquina</th><th scope="col" className="num">Planejado</th><th scope="col">Entrega</th><th scope="col">Ações</th></tr></thead>
                  <tbody>
                    {queue.map((o) => {
                      const sameMachine = queue.filter((x) => x.machine_id === o.machine_id)
                      const k = sameMachine.findIndex((x) => x.id === o.id)
                      return (
                        <tr key={o.id}>
                          <td className="num"><b>{o.code}</b></td>
                          <td>{o.product || <span className="muted">—</span>}{o.mold && <span className="muted small"> · molde {o.mold.code}</span>}</td>
                          <td>{o.machine_name ?? o.machine_id}</td>
                          <td className="num">{o.planned.toLocaleString('pt-BR')}</td>
                          <td className="num">{o.due ? dateTime(o.due) : <span className="muted">—</span>}</td>
                          <td>
                            <span className="form-actions">
                              <button className="btn primary" disabled={busy.has(o.machine_id)} title={busy.has(o.machine_id) ? 'A máquina já tem uma ordem em andamento.' : undefined}
                                onClick={() => act(() => orderAction(o.id, 'start'))}><Play size={14} aria-hidden="true" />Iniciar</button>
                              <button className="btn icon" aria-label={`Subir ${o.code} na fila`} disabled={k === 0} onClick={() => act(() => orderAction(o.id, 'move', -1))}><ArrowUp size={14} /></button>
                              <button className="btn icon" aria-label={`Descer ${o.code} na fila`} disabled={k === sameMachine.length - 1} onClick={() => act(() => orderAction(o.id, 'move', 1))}><ArrowDown size={14} /></button>
                              <button className="btn icon" aria-label={`Editar ${o.code}`} onClick={() => setEditing(o)}><Pencil size={14} /></button>
                              {confirm?.id === o.id && confirm.what === 'delete' ? (
                                <span className="confirm">
                                  <button className="btn danger" onClick={() => act(() => deleteOrder(o.id))}>Excluir {o.code}</button>
                                  <button className="btn" onClick={() => setConfirm(null)}>Cancelar</button>
                                </span>
                              ) : (
                                <button className="btn icon" aria-label={`Excluir ${o.code}`} onClick={() => setConfirm({ id: o.id, what: 'delete' })}><Trash2 size={14} /></button>
                              )}
                            </span>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="panel" aria-label="Concluídas">
            <div className="panel-head"><h3>Concluídas</h3></div>
            {data && done.length === 0 && <p className="muted" style={{ margin: 0 }}>Nenhuma ordem concluída ainda.</p>}
            {done.length > 0 && (
              <div className="table-wrap">
                <table>
                  <thead><tr><th scope="col">Ordem</th><th scope="col">Produto</th><th scope="col">Máquina</th><th scope="col" className="num">Planejado</th><th scope="col" className="num">Produzido</th><th scope="col">Início → fim</th><th scope="col" className="num">Duração</th></tr></thead>
                  <tbody>
                    {done.map((o) => (
                      <tr key={o.id}>
                        <td className="num"><b>{o.code}</b></td>
                        <td>{o.product || <span className="muted">—</span>}</td>
                        <td>{o.machine_name ?? o.machine_id}</td>
                        <td className="num">{o.planned.toLocaleString('pt-BR')}</td>
                        <td className="num">{o.produced.toLocaleString('pt-BR')}<span className="muted small"> ({o.progress.toLocaleString('pt-BR')}%)</span></td>
                        <td className="num small">{o.started_at ? dateTime(o.started_at) : '—'} → {o.finished_at ? dateTime(o.finished_at) : '—'}</td>
                        <td className="num">{o.started_at && o.finished_at ? duration(o.finished_at - o.started_at) : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>

        {editing && (
          <OrderForm key={editing === 'new' ? 'new' : editing.id} order={editing === 'new' ? null : editing}
            machines={machines?.machines.map((m) => ({ id: m.id, name: m.name, client_id: m.client_id ?? null })) ?? []}
            defaultMachine={machine ? Number(machine) : (machines?.machines.length === 1 ? machines.machines[0].id : undefined)}
            onClose={() => setEditing(null)} onSaved={() => { setEditing(null); reload() }} />
        )}
      </div>
    </div>
  )
}

interface Draft { code: string; product: string; planned: string; machine_id: string; mold_id: string; due: string; notes: string }

const toLocalInput = (ts: number | null) => {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

function OrderForm({ order, machines, defaultMachine, onClose, onSaved }: {
  order: Order | null; machines: { id: number; name: string; client_id: number | null }[]; defaultMachine?: number; onClose: () => void; onSaved: () => void
}) {
  const molds = usePoll<{ molds: Mold[] }>('/api/molds', 60000).data?.molds ?? []
  const [d, setD] = useState<Draft>(order
    ? { code: order.code, product: order.product, planned: String(order.planned), machine_id: String(order.machine_id),
        mold_id: order.mold_id != null ? String(order.mold_id) : '', due: toLocalInput(order.due), notes: order.notes }
    : { code: '', product: '', planned: '', machine_id: defaultMachine ? String(defaultMachine) : '', mold_id: '', due: '', notes: '' })
  const [touched, setTouched] = useState<Partial<Record<keyof Draft, boolean>>>({})
  const [busy, setBusy] = useState(false)
  const [errs, setErrs] = useState<string[]>([])
  const v: Partial<Record<keyof Draft, string>> = {}
  if (!d.code.trim()) v.code = 'Informe o número da ordem.'
  if (!/^\d+$/.test(d.planned) || +d.planned < 1) v.planned = 'Use um número inteiro maior que zero.'
  if (!d.machine_id) v.machine_id = 'Escolha a máquina.'
  const show = (k: keyof Draft) => (touched[k] ? v[k] : undefined)
  const set = (k: keyof Draft) => (e: { target: { value: string } }) => setD({ ...d, [k]: e.target.value })
  const blur = (k: keyof Draft) => () => setTouched({ ...touched, [k]: true })
  const lockedMachine = !!order && order.status !== 'fila'
  // molde só do mesmo cliente da máquina escolhida (cada cliente tem o seu catálogo)
  const chosen = machines.find((m) => String(m.id) === d.machine_id)
  const moldOptions = chosen ? molds.filter((m) => (m.client_id ?? null) === chosen.client_id) : []

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (Object.keys(v).length) { setTouched({ code: true, planned: true, machine_id: true }); return }
    setBusy(true); setErrs([])
    try {
      await saveOrder({ code: d.code.trim(), product: d.product.trim(), planned: +d.planned, machine_id: +d.machine_id,
        mold_id: d.mold_id ? +d.mold_id : null, due: d.due ? new Date(d.due).getTime() / 1000 : null, notes: d.notes }, order?.id)
      onSaved()
    } catch (err) { setErrs(err instanceof ApiError ? err.messages : [String(err)]) } finally { setBusy(false) }
  }

  return (
    <form className="panel form-grid" onSubmit={submit} aria-label={order ? `Editar ordem ${order.code}` : 'Nova ordem'}>
      <div className="panel-head"><h3>{order ? `Editar ordem ${order.code}` : 'Nova ordem'}</h3><span className="spacer" />
        <button type="button" className="btn icon" onClick={onClose} aria-label="Fechar"><X size={16} /></button></div>
      <label className="field">Número da ordem
        <input value={d.code} onChange={set('code')} onBlur={blur('code')} aria-invalid={show('code') ? true : undefined} />
        {show('code') ? <span className="field-error">{show('code')}</span> : <span className="field-hint">Ex.: OP-2026-0153</span>}</label>
      <label className="field">Produto
        <input value={d.product} onChange={set('product')} /><span className="field-hint">Ex.: Copinho 200 ml</span></label>
      <label className="field">Quantidade planejada (peças)
        <input inputMode="numeric" value={d.planned} onChange={set('planned')} onBlur={blur('planned')} aria-invalid={show('planned') ? true : undefined} />
        {show('planned') && <span className="field-error">{show('planned')}</span>}</label>
      <label className="field">Máquina
        <select value={d.machine_id} onChange={(e) => setD({ ...d, machine_id: e.target.value, mold_id: '' })} onBlur={blur('machine_id')} disabled={lockedMachine}>
          <option value="">Escolha…</option>
          {machines.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
        </select>
        {show('machine_id') ? <span className="field-error">{show('machine_id')}</span>
          : lockedMachine && <span className="field-hint">A máquina só muda enquanto a ordem está na fila.</span>}</label>
      <label className="field">Molde (opcional)
        <select value={d.mold_id} onChange={set('mold_id')} disabled={!chosen}>
          <option value="">Sem molde definido</option>
          {moldOptions.map((m) => <option key={m.id} value={m.id}>{m.code}{m.name && ` · ${m.name}`} · {m.active_cavities} cav.</option>)}
        </select>
        <span className="field-hint">{chosen ? 'Ao iniciar a ordem, este molde é montado na máquina.' : 'Escolha a máquina primeiro: aparecem os moldes do cliente dela.'}</span></label>
      <label className="field">Entrega (opcional)
        <input type="datetime-local" value={d.due} onChange={set('due')} /></label>
      <label className="field">Observações<textarea rows={2} value={d.notes} onChange={set('notes')} /></label>
      {errs.length > 0 && <div className="banner error" role="alert"><AlertTriangle size={16} aria-hidden="true" /><div>{errs.map((x) => <p key={x}>{x}</p>)}</div></div>}
      <div className="form-actions">
        <button className="btn primary" type="submit" disabled={busy}>{busy ? 'Salvando…' : order ? 'Salvar ordem' : 'Cadastrar ordem'}</button>
        <button className="btn" type="button" onClick={onClose}>Cancelar</button>
      </div>
    </form>
  )
}
