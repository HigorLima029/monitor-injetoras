import { AlertTriangle, Gauge } from 'lucide-react'
import type { Oee } from './api'
import { usePoll } from './api'
import { duration } from './format'

const pct = (x: number | null) => (x == null ? '—' : `${(x * 100).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}%`)
const tone = (x: number | null) => (x == null ? 'none' : x >= 0.85 ? 'good' : x >= 0.6 ? 'mid' : 'low')

function Bar({ label, value, hint }: { label: string; value: number | null; hint: string }) {
  return (
    <div className="oee-bar">
      <div className="oee-bar-head"><span>{label}</span><b className="num">{pct(value)}</b></div>
      <div className={`pbar ${tone(value)}`}><span style={{ width: `${Math.min(100, (value ?? 0) * 100)}%` }} /></div>
      <span className="muted small">{hint}</span>
    </div>
  )
}

/** OEE do turno (ou do dia) com as três partes, para ver onde está a perda. */
export function OeeCard() {
  const o = usePoll<Oee>('/api/oee?period=atual', 30000).data
  if (!o) return null
  return (
    <section className="panel oee-card" aria-label="OEE">
      <div className="panel-head">
        <h3><Gauge size={16} aria-hidden="true" /> OEE · {o.label}</h3>
        <span className="spacer" />
        <span className={`oee-big ${tone(o.oee)}`}>{pct(o.oee)}</span>
      </div>
      <div className="oee-bars">
        <Bar label="Disponibilidade" value={o.availability}
          hint={`Produzindo ${duration(o.run_seconds)} de ${duration(o.planned_seconds)} planejados · parado ${duration(o.unplanned_stop_seconds)}`} />
        <Bar label="Desempenho" value={o.performance}
          hint={o.performance == null ? 'Sem ciclo padrão no molde' : `${o.cycles.toLocaleString('pt-BR')} ciclos · ideal ${duration(o.ideal_seconds)}`} />
        <Bar label="Qualidade" value={o.quality}
          hint={`${o.pieces.toLocaleString('pt-BR')} peças · ${o.bad.toLocaleString('pt-BR')} refugo`} />
      </div>
      {o.warnings.length > 0 && (
        <ul className="oee-warn">{o.warnings.map((w) => <li key={w}><AlertTriangle size={13} aria-hidden="true" /> {w}</li>)}</ul>
      )}
    </section>
  )
}

/** OEE por dia (ou por turno) para a página de Produção. */
export function OeeTable() {
  const d = usePoll<{ rows: Oee[]; shifts: string }>('/api/oee/daily?days=7', 120000).data
  if (!d) return null
  return (
    <section className="panel" aria-label="OEE por dia">
      <div className="panel-head"><h3>OEE {d.shifts ? 'por turno' : 'por dia'} · últimos 7 dias</h3></div>
      {d.rows.length === 0 ? <p className="muted" style={{ margin: 0 }}>Sem leituras desta máquina nos últimos 7 dias.</p> : (
        <div className="table-wrap">
          <table>
            <thead><tr><th scope="col">Dia</th><th scope="col">{d.shifts ? 'Turno' : 'Período'}</th><th scope="col" className="num">OEE</th>
              <th scope="col" className="num">Disponib.</th><th scope="col" className="num">Desemp.</th><th scope="col" className="num">Qualidade</th>
              <th scope="col" className="num">Lido</th><th scope="col" className="num">Parado</th><th scope="col" className="num">Peças</th></tr></thead>
            <tbody>
              {d.rows.map((r) => (
                <tr key={r.start}>
                  <td className="num">{r.day}</td><td>{r.label}</td>
                  <td className="num"><b className={`oee-num ${tone(r.oee)}`}>{pct(r.oee)}</b></td>
                  <td className="num">{pct(r.availability)}</td><td className="num">{pct(r.performance)}</td><td className="num">{pct(r.quality)}</td>
                  <td className="num">{duration(r.monitored_seconds)}</td><td className="num">{duration(r.unplanned_stop_seconds)}</td>
                  <td className="num">{r.pieces.toLocaleString('pt-BR')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted small" style={{ margin: '8px 0 0' }}>"Lido" é o tempo em que o Monitor estava lendo a máquina: o resto fica fora do cálculo.</p>
    </section>
  )
}
