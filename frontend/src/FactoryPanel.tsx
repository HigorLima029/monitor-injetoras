import { AlertTriangle, Expand, Minimize } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { num, usePoll } from './api'
import type { Alarms, Live, Machine, MachineList, Oee, Order, PeripheralLive } from './api'
import { duration, fmt } from './format'
import { GenericMachine } from './MachineArt'
import { ACAO_TEXT } from './PeripheralCards'

/**
 * Painel da fábrica: tela para deixar numa TV, no estilo dos painéis do iChen.
 * Tudo se atualiza sozinho. Os números de produção, OEE e alarmes são da máquina aberta
 * (é a que o Monitor está lendo); as outras aparecem com estado online/offline.
 */
type Estado = 'produzindo' | 'parada' | 'alarme' | 'offline' | 'online' | 'desconhecido'
const ESTADO_TXT: Record<Estado, string> = {
  produzindo: 'Produzindo', parada: 'Parada', alarme: 'Em alarme', offline: 'Offline',
  online: 'Online', desconhecido: 'Sem verificação',
}

function estadoDe(m: Machine, activeId: number | null, live: Live | null): Estado {
  if (m.id === activeId && live) return live.status.connected ? live.status.state : 'offline'
  const st = m.status
  if (st?.online === true && st.state) return st.state as Estado  // simulada em segundo plano (demo)
  if (st?.online === true) return 'online'
  if (st?.online === false) return 'offline'
  return 'desconhecido'
}

/** Anel de porcentagem (Disponibilidade, Desempenho, Qualidade, OEE). */
function Ring({ label, value, main = false }: { label: string; value: number | null; main?: boolean }) {
  const pct = value === null ? null : Math.max(0, Math.min(1, value))
  const r = 52
  const c = 2 * Math.PI * r
  const tone = pct === null ? 'none' : pct >= 0.85 ? 'good' : pct >= 0.6 ? 'warn' : 'bad'
  return (
    <figure className={`fp-ring ${tone}${main ? ' main' : ''}`}>
      <svg viewBox="0 0 128 128" role="img" aria-label={`${label}: ${pct === null ? 'sem dados' : `${fmt(pct * 100, 1)}%`}`}>
        <circle cx="64" cy="64" r={r} className="track" />
        {pct !== null && (
          <circle cx="64" cy="64" r={r} className="bar" strokeDasharray={`${c * pct} ${c}`} transform="rotate(-90 64 64)" />
        )}
        <text x="64" y="70" textAnchor="middle">{pct === null ? '—' : `${fmt(pct * 100, pct >= 0.995 ? 0 : 1)}%`}</text>
      </svg>
      <figcaption>{label}</figcaption>
    </figure>
  )
}

/** Número grande em "dígitos de placar", como o Actual Output do iChen. */
function Digits({ value }: { value: number | null }) {
  const s = value === null ? '—' : String(Math.max(0, Math.round(value))).padStart(5, '0')
  return <span className="fp-digits" aria-label={value === null ? 'sem dados' : String(Math.round(value))}>{[...s].map((d, i) => <b key={i}>{d}</b>)}</span>
}

function Relogio() {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => { const t = window.setInterval(() => setNow(new Date()), 1000); return () => window.clearInterval(t) }, [])
  return (
    <span className="fp-clock">
      {now.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit', year: 'numeric' })}
      <b>{now.toLocaleTimeString('pt-BR')}</b>
    </span>
  )
}

export function FactoryPanel({ live }: { live: Live | null }) {
  const root = useRef<HTMLDivElement>(null)
  const [full, setFull] = useState(false)
  const [period, setPeriod] = useState<'hoje' | 'atual'>('hoje')
  const list = usePoll<MachineList>('/api/machines', 10000).data
  const activeId = list?.active_id ?? null
  const oee = usePoll<Oee>(`/api/oee?period=${period}`, 15000).data
  const orders = usePoll<{ orders: Order[] }>(activeId ? `/api/orders?machine_id=${activeId}` : null, 15000).data?.orders
  const alarms = usePoll<Alarms>('/api/alarms?hours=24', 15000).data
  // números de hoje de todas as máquinas que têm histórico (no demo, todas) e as ordens de cada uma
  const fleet = usePoll<{ machines: { id: number; pieces: number; oee: number | null; avg_cycle: number | null; coverage: number }[] }>(
    '/api/compare?period=hoje', 30000).data?.machines ?? []
  const allOrders = usePoll<{ orders: Order[] }>('/api/orders', 30000).data?.orders ?? []
  const peris = usePoll<{ peripherals: PeripheralLive[] }>('/api/peripherals/live', 10000).data?.peripherals ?? []

  useEffect(() => {
    const on = () => setFull(document.fullscreenElement === root.current)
    document.addEventListener('fullscreenchange', on)
    return () => document.removeEventListener('fullscreenchange', on)
  }, [])
  const toggleFull = () => {
    if (document.fullscreenElement) void document.exitFullscreen()
    else void root.current?.requestFullscreen?.()
  }

  const machines = list?.machines ?? []
  const estados = machines.map((m) => estadoDe(m, activeId, live))
  const count = (e: Estado[]) => estados.filter((x) => e.includes(x)).length
  const ordem = orders?.find((o) => o.status === 'andamento') ?? orders?.find((o) => o.status === 'pausada') ?? null
  const v = live?.values ?? {}
  const active = machines.find((m) => m.id === activeId)

  const eventos = [...(alarms?.events ?? [])].sort((a, b) => (a.ended === null ? 0 : 1) - (b.ended === null ? 0 : 1) || b.started - a.started).slice(0, 8)
  const periAlarmes = peris.filter((p) => p.state === 'alarme')
  const now = Date.now() / 1000

  return (
    <div ref={root} className={`factory-panel${full ? ' is-full' : ''}`}>
      <header className="fp-head">
        <img className="fp-logo" src="/logo-chenhsong.png" alt="Chen Hsong" onError={(e) => { e.currentTarget.style.display = 'none' }} />
        <h2>Painel de Monitoramento da Produção</h2>
        <div className="fp-head-right">
          <Relogio />
          <button className="btn" onClick={toggleFull} aria-label={full ? 'Sair da tela cheia' : 'Tela cheia'}>
            {full ? <Minimize size={15} aria-hidden="true" /> : <Expand size={15} aria-hidden="true" />}{full ? 'Sair' : 'Tela cheia'}
          </button>
        </div>
      </header>

      {/* Produção do dia na máquina aberta */}
      <section className="fp-row fp-output" aria-label="Produção">
        <div className="fp-box">
          <span className="fp-label">Meta da ordem</span>
          <strong className="fp-big">{ordem ? fmt(ordem.planned, 0) : '—'}</strong>
          <span className="fp-note">{ordem ? `${ordem.code}${ordem.product ? ` · ${ordem.product}` : ''}` : 'sem ordem em andamento'}</span>
        </div>
        <div className="fp-box center">
          <span className="fp-label">Peças produzidas · {oee?.label?.toLowerCase() ?? 'hoje'}</span>
          <Digits value={oee ? oee.pieces : null} />
          <span className="fp-note">{active ? active.name : 'nenhuma máquina aberta'}</span>
        </div>
        <div className="fp-box">
          <span className="fp-label">Refugo</span>
          <strong className="fp-big">{oee ? fmt(oee.bad, 0) : '—'}</strong>
          <span className="fp-note">{oee && oee.pieces > 0 ? `${fmt((oee.bad / oee.pieces) * 100, 1)}% das peças` : '—'}</span>
        </div>
      </section>

      {/* Estado das máquinas */}
      <section className="fp-row fp-status" aria-label="Estado das máquinas">
        <div className="fp-total"><span>Total</span><b>{machines.length}</b></div>
        <div className="fp-st produzindo"><i /><span>Produzindo</span><b>{count(['produzindo'])}</b></div>
        <div className="fp-st parada"><i /><span>Parada</span><b>{count(['parada', 'online'])}</b></div>
        <div className="fp-st alarme"><i /><span>Em alarme</span><b>{count(['alarme'])}</b></div>
        <div className="fp-st offline"><i /><span>Offline</span><b>{count(['offline', 'desconhecido'])}</b></div>
      </section>

      {/* OEE */}
      <section className="fp-row fp-oee" aria-label="Indicadores">
        <div className="fp-periods" role="group" aria-label="Período">
          <button className={period === 'hoje' ? 'on' : ''} onClick={() => setPeriod('hoje')} aria-pressed={period === 'hoje'}>Hoje</button>
          <button className={period === 'atual' ? 'on' : ''} onClick={() => setPeriod('atual')} aria-pressed={period === 'atual'}>Turno</button>
        </div>
        <Ring label="Disponibilidade" value={oee?.availability ?? null} />
        <Ring label="Desempenho" value={oee?.performance ?? null} />
        <Ring label="Qualidade" value={oee?.quality ?? null} />
        <Ring label="OEE" value={oee?.oee ?? null} main />
        <div className="fp-oee-note">
          <span>Produzindo {oee ? duration(oee.run_seconds) : '—'}</span>
          <span>Parada {oee ? duration(oee.unplanned_stop_seconds) : '—'}</span>
          <span>{oee ? `${fmt(oee.cycles, 0)} ciclos` : '—'}</span>
        </div>
      </section>

      {/* Cartões das máquinas */}
      <section className="fp-cards" aria-label="Máquinas">
        {machines.map((m, i) => {
          const est = estados[i]
          const isActive = m.id === activeId
          const ordemM = isActive ? ordem
            : allOrders.find((o) => o.machine_id === m.id && o.status === 'andamento')
              ?? allOrders.find((o) => o.machine_id === m.id && o.status === 'pausada') ?? null
          const hoje = fleet.find((f) => f.id === m.id && f.coverage > 0)
          const prog = ordemM ? ordemM.progress : null // 0 a 100
          const mp = isActive ? peris.filter((p) => p.machine_id === m.id) : []
          return (
            <article key={m.id} className={`fp-card ${est}`}>
              <header><strong>{m.name}</strong><span className={`fp-badge ${est}`}>{ESTADO_TXT[est]}</span></header>
              <div className="fp-img">
                {m.image_v ? <img src={`/api/machines/${m.id}/image?v=${m.image_v}`} alt="" /> : <GenericMachine />}
              </div>
              {isActive ? (
                <dl>
                  <div><dt>Ordem</dt><dd>{ordem?.code ?? '—'}</dd></div>
                  <div><dt>Produto</dt><dd>{ordem?.product || m.mold?.mold_name || '—'}</dd></div>
                  <div><dt>Ciclo</dt><dd>{fmt(num(v.CycleMonitor), 1)} s</dd></div>
                  <div><dt>Produzido</dt><dd>{ordem ? `${fmt(ordem.produced, 0)} / ${fmt(ordem.planned, 0)}` : '—'}</dd></div>
                  {mp.map((p) => <div key={p.id}><dt>{p.name}</dt><dd className={`peri ${p.state}`}>{ACAO_TEXT[p.estado ?? ''] ?? p.estado ?? p.state}</dd></div>)}
                </dl>
              ) : hoje ? (
                <dl>
                  <div><dt>Ordem</dt><dd>{ordemM?.code ?? '—'}</dd></div>
                  <div><dt>Produto</dt><dd>{ordemM?.product || m.mold?.mold_name || '—'}</dd></div>
                  <div><dt>Peças hoje</dt><dd>{fmt(hoje.pieces, 0)}</dd></div>
                  <div><dt>OEE hoje</dt><dd>{hoje.oee === null ? '—' : `${fmt(hoje.oee * 100, 1)}%`}</dd></div>
                </dl>
              ) : (
                <p className="fp-muted">{est === 'offline' ? 'Sem comunicação' : 'Números aparecem quando esta máquina estiver aberta no Monitor'}</p>
              )}
              <div className="fp-progress">
                <span>Progresso</span>
                <div><i style={{ width: `${Math.min(100, prog ?? 0)}%` }} /></div>
                <b>{prog === null ? '—' : `${fmt(prog, 0)}%`}</b>
              </div>
            </article>
          )
        })}
      </section>

      {/* Alarmes */}
      <section className="fp-alarms" aria-label="Alarmes das últimas 24 horas">
        <h3><AlertTriangle size={16} aria-hidden="true" /> Alarmes · últimas 24 h</h3>
        {eventos.length === 0 && periAlarmes.length === 0 ? (
          <p className="fp-muted">Nenhum alarme nas últimas 24 horas.</p>
        ) : (
          <table>
            <thead><tr><th>Máquina</th><th>Alarme</th><th>Início</th><th>Situação</th><th>Duração</th></tr></thead>
            <tbody>
              {periAlarmes.map((p) => (
                <tr key={`p${p.id}`} className="on"><td>{active?.name ?? '—'}</td><td>{p.name}: {ACAO_TEXT[p.estado ?? ''] ?? p.estado}</td><td>—</td><td>Ativo</td><td>—</td></tr>
              ))}
              {eventos.map((e) => (
                <tr key={`${e.tag}${e.started}`} className={e.ended === null ? 'on' : ''}>
                  <td>{active?.name ?? '—'}</td>
                  <td>{e.label}</td>
                  <td>{new Date(e.started * 1000).toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}</td>
                  <td>{e.ended === null ? 'Ativo' : 'Resolvido'}</td>
                  <td>{duration((e.ended ?? now) - e.started)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )
}
