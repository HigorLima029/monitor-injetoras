import { AlertTriangle, Expand, Minimize } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { usePoll } from './api'
import { duration, fmt } from './format'
import { GenericMachine } from './MachineArt'
import { machineHref } from './routes'
import { logoUrl, useBrand } from './brand'

/**
 * Painel da fábrica: tela para deixar numa TV, no estilo dos painéis do iChen.
 * Tudo se atualiza sozinho. Mostra todas as máquinas que a pessoa vê (cliente: só as dele),
 * com os números de hoje de cada uma, os totais da fábrica e os alarmes das últimas 24 h.
 */
type Estado = 'produzindo' | 'parada' | 'alarme' | 'offline' | 'online' | 'desconhecido'
const ESTADO_TXT: Record<Estado, string> = {
  produzindo: 'Produzindo', parada: 'Parada', alarme: 'Em alarme', offline: 'Offline',
  online: 'Online', desconhecido: 'Sem verificação',
}

interface FactoryOrder { code: string; product: string; planned: number; produced: number; status: string; progress: number }
interface FactoryMachine {
  id: number; name: string; client: string; pieces: number; bad: number; oee: number | null; coverage: number
  avg_cycle: number | null; mold: string | null; state: string | null; online: boolean | null
  image_v: number | null; order: FactoryOrder | null
}
interface FactoryAlarm { machine_id: number; machine_name: string; label: string; started: number; ended: number | null; last_seen: number | null }
interface Factory {
  label: string; machines: FactoryMachine[]; alarms: FactoryAlarm[]
  totals: { pieces: number; bad: number; cycles: number; run_seconds: number; unplanned_stop_seconds: number
    availability: number | null; performance: number | null; quality: number | null; oee: number | null }
}

function estadoDe(m: FactoryMachine): Estado {
  if (m.online === false) return 'offline'
  if (m.online === true) return (m.state as Estado) || 'online'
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

export function FactoryPanel() {
  const brand = useBrand()
  const root = useRef<HTMLDivElement>(null)
  const [full, setFull] = useState(false)
  const data = usePoll<Factory>('/api/factory', 15000).data

  useEffect(() => {
    const on = () => setFull(document.fullscreenElement === root.current)
    document.addEventListener('fullscreenchange', on)
    return () => document.removeEventListener('fullscreenchange', on)
  }, [])
  const toggleFull = () => {
    if (document.fullscreenElement) void document.exitFullscreen()
    else void root.current?.requestFullscreen?.()
  }

  const machines = data?.machines ?? []
  const t = data?.totals
  const estados = machines.map(estadoDe)
  const count = (e: Estado[]) => estados.filter((x) => e.includes(x)).length
  const metas = machines.filter((m) => m.order)
  const meta = metas.reduce((n, m) => n + (m.order?.planned ?? 0), 0)
  const now = Date.now() / 1000
  const clientLogo = logoUrl(brand)

  return (
    <div ref={root} className={`factory-panel${full ? ' is-full' : ''}`}>
      <header className="fp-head">
        {clientLogo
          ? <img className="fp-logo" src={clientLogo} alt="Logo do cliente" />
          : <img className="fp-logo" src="/logo-chenhsong.png" alt="Chen Hsong" onError={(e) => { e.currentTarget.style.display = 'none' }} />}
        <h2>Painel de Monitoramento da Produção</h2>
        <div className="fp-head-right">
          <Relogio />
          <button className="btn" onClick={toggleFull} aria-label={full ? 'Sair da tela cheia' : 'Tela cheia'}>
            {full ? <Minimize size={15} aria-hidden="true" /> : <Expand size={15} aria-hidden="true" />}{full ? 'Sair' : 'Tela cheia'}
          </button>
        </div>
      </header>

      {/* Produção de hoje, somando as máquinas */}
      <section className="fp-row fp-output" aria-label="Produção">
        <div className="fp-box">
          <span className="fp-label">Meta das ordens em andamento</span>
          <strong className="fp-big">{metas.length ? fmt(meta, 0) : '—'}</strong>
          <span className="fp-note">{metas.length ? `${metas.length} ${metas.length === 1 ? 'ordem' : 'ordens'}` : 'sem ordem em andamento'}</span>
        </div>
        <div className="fp-box center">
          <span className="fp-label">Peças produzidas · hoje</span>
          <Digits value={t ? t.pieces : null} />
          <span className="fp-note">{machines.length === 1 ? machines[0].name : `${machines.length} máquinas`}</span>
        </div>
        <div className="fp-box">
          <span className="fp-label">Refugo</span>
          <strong className="fp-big">{t ? fmt(t.bad, 0) : '—'}</strong>
          <span className="fp-note">{t && t.pieces > 0 ? `${fmt((t.bad / t.pieces) * 100, 1)}% das peças` : '—'}</span>
        </div>
      </section>

      {/* Estado das máquinas agora */}
      <section className="fp-row fp-status" aria-label="Estado das máquinas">
        <div className="fp-total"><span>Total</span><b>{machines.length}</b></div>
        <div className="fp-st produzindo"><i /><span>Produzindo</span><b>{count(['produzindo'])}</b></div>
        <div className="fp-st parada"><i /><span>Parada</span><b>{count(['parada', 'online'])}</b></div>
        <div className="fp-st alarme"><i /><span>Em alarme</span><b>{count(['alarme'])}</b></div>
        <div className="fp-st offline"><i /><span>Offline</span><b>{count(['offline', 'desconhecido'])}</b></div>
      </section>

      {/* OEE da fábrica hoje */}
      <section className="fp-row fp-oee" aria-label="Indicadores">
        <div className="fp-periods" aria-hidden="true"><button className="on" tabIndex={-1}>Hoje</button></div>
        <Ring label="Disponibilidade" value={t?.availability ?? null} />
        <Ring label="Desempenho" value={t?.performance ?? null} />
        <Ring label="Qualidade" value={t?.quality ?? null} />
        <Ring label="OEE" value={t?.oee ?? null} main />
        <div className="fp-oee-note">
          <span>Produzindo {t ? duration(t.run_seconds) : '—'}</span>
          <span>Parada {t ? duration(t.unplanned_stop_seconds) : '—'}</span>
          <span>{t ? `${fmt(t.cycles, 0)} ciclos` : '—'}</span>
        </div>
      </section>

      {/* Cartões das máquinas */}
      <section className="fp-cards" aria-label="Máquinas">
        {machines.map((m, i) => {
          const est = estados[i]
          const o = m.order
          return (
            <a key={m.id} className={`fp-card ${est}`} href={machineHref(m.id)}>
              <header><strong>{m.name}</strong><span className={`fp-badge ${est}`}>{ESTADO_TXT[est]}</span></header>
              <div className="fp-img">
                {m.image_v ? <img src={`/api/machines/${m.id}/image?v=${m.image_v}`} alt="" /> : <GenericMachine />}
              </div>
              {m.coverage > 0 || o ? (
                <dl>
                  <div><dt>Ordem</dt><dd>{o?.code ?? '—'}</dd></div>
                  <div><dt>Produto</dt><dd>{o?.product || m.mold || '—'}</dd></div>
                  <div><dt>Peças hoje</dt><dd>{fmt(m.pieces, 0)}</dd></div>
                  <div><dt>OEE hoje</dt><dd>{m.oee === null ? '—' : `${fmt(m.oee * 100, 1)}%`}</dd></div>
                  <div><dt>Ciclo médio</dt><dd>{m.avg_cycle === null ? '—' : `${fmt(m.avg_cycle, 1)} s`}</dd></div>
                </dl>
              ) : (
                <p className="fp-muted">{est === 'offline' ? 'Sem comunicação' : 'Ainda sem leituras hoje'}</p>
              )}
              <div className="fp-progress">
                <span>Progresso</span>
                <div><i style={{ width: `${Math.min(100, o?.progress ?? 0)}%` }} /></div>
                <b>{o ? `${fmt(o.progress, 0)}%` : '—'}</b>
              </div>
            </a>
          )
        })}
      </section>

      {/* Alarmes de todas as máquinas */}
      <section className="fp-alarms" aria-label="Alarmes das últimas 24 horas">
        <h3><AlertTriangle size={16} aria-hidden="true" /> Alarmes · últimas 24 h</h3>
        {!data ? <p className="fp-muted">Carregando…</p> : data.alarms.length === 0 ? (
          <p className="fp-muted">Nenhum alarme nas últimas 24 horas.</p>
        ) : (
          <table>
            <thead><tr><th>Máquina</th><th>Alarme</th><th>Início</th><th>Situação</th><th>Duração</th></tr></thead>
            <tbody>
              {data.alarms.map((e) => (
                <tr key={`${e.machine_id}-${e.label}-${e.started}`} className={e.ended === null && e.last_seen === null ? 'on' : ''}>
                  <td>{e.machine_name}</td>
                  <td>{e.label}</td>
                  <td>{new Date(e.started * 1000).toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}</td>
                  <td>{e.last_seen !== null ? 'Sem comunicação' : e.ended === null ? 'Ativo' : 'Resolvido'}</td>
                  <td>{duration(Math.max(0, (e.ended ?? e.last_seen ?? now) - e.started))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )
}
