import { ChevronDown, ChevronUp, Container, Factory } from 'lucide-react'
import { useState } from 'react'
import { usePoll } from './api'
import type { PeripheralLive, PeripheralState } from './api'
import { ago } from './format'

const STATE_TEXT: Record<PeripheralState, string> = {
  succao: 'Sucção',
  standby: 'Standby',
  alarme: 'Alarme',
  offline: 'Sem comunicação',
  desligado: 'Desligado',
  desativado: 'Leitura desligada',
  outro: 'Em operação',
}

/** verde = sucção; cinza = standby/desligado; vermelho = alarme ou sem comunicação */
const STATE_TONE: Record<PeripheralState, 'good' | 'idle' | 'bad'> = {
  succao: 'good', outro: 'good', standby: 'idle', desligado: 'idle', desativado: 'idle', alarme: 'bad', offline: 'bad',
}

export const ACAO_TEXT: Record<string, string> = {
  Desligado: 'Desligado', Standby: 'Standby', Succao: 'Sucção', AguardandoDescarga: 'Aguardando descarga',
  LimpezaFiltro: 'Limpando filtro', AguardandoMotorParar: 'Aguardando motor parar',
  AlarmeFiltroEntupido: 'Alarme: filtro entupido', AlarmeFaltaMaterial: 'Alarme: falta de material',
}

/** Entradas onde "sim" é problema: ficam vermelhas, não verdes. */
const IO_TEXT: Record<string, { label: string; problem?: boolean }> = {
  EntradaFaltaMaterial: { label: 'Sensor de falta de material', problem: true },
  EntradaFiltroEntupido: { label: 'Sensor de filtro entupido', problem: true },
  SaidaSuccao: { label: 'Saída de sucção' },
  SaidaValvulaSopro: { label: 'Válvula de sopro' },
  SaidaAlarme: { label: 'Saída de alarme', problem: true },
}

function Light({ on, problem }: { on: boolean; problem?: boolean }) {
  const tone = on ? (problem ? 'bad' : 'good') : 'idle'
  return <span className={`peri-light ${tone}`} aria-hidden="true" />
}

function PeripheralCard({ p, machineName }: { p: PeripheralLive; machineName: string }) {
  const [open, setOpen] = useState(false)
  const tone = STATE_TONE[p.state] ?? 'idle'
  const fmtVal = (v: number | null, unit: string) => (v === null || v === undefined ? '—' : `${v}${unit ? ` ${unit}` : ''}`)
  return (
    <section className={`panel peri-card ${tone}`} aria-label={`Periférico ${p.name}`}>
      <div className="peri-head">
        {/* imagens provisórias: o desenho da injetora e do Shini entram na tela nova */}
        <div className="peri-pics" aria-hidden="true">
          <span className="peri-pic big"><Factory size={30} /></span>
          <span className="peri-pic small"><Container size={18} /></span>
        </div>
        <div className="peri-title">
          <strong>{p.name}</strong>
          <span className="muted small">{p.kind_label} · ligado em {machineName}</span>
        </div>
        <span className="spacer" />
        <span className={`peri-chip ${tone}`} role="status">
          <span className="dot" aria-hidden="true" />{STATE_TEXT[p.state] ?? p.state}
        </span>
        <button className="btn" onClick={() => setOpen(!open)} aria-expanded={open}>
          {open ? <ChevronUp size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}Detalhes
        </button>
      </div>
      <p className="peri-estado">
        {p.state === 'offline' && p.connected ? 'O gateway responde, mas o Shini não responde na RS485.'
          : p.state === 'offline' ? (p.last_error ? `Sem comunicação com o gateway: ${p.last_error}` : 'Sem comunicação com o gateway.')
            : p.estado ?? '—'}
        {p.last_ok && <span className="muted small"> · leitura {ago(p.last_ok, Date.now() / 1000)}</span>}
      </p>
      {open && (
        <div className="peri-detail">
          <div>
            <h4>Ação atual</h4>
            <ul className="peri-list">
              {Object.entries(p.acao).map(([k, on]) => (
                <li key={k}><Light on={on} problem={k.startsWith('Alarme')} />{ACAO_TEXT[k] ?? k}</li>
              ))}
            </ul>
          </div>
          <div>
            <h4>Entradas e saídas</h4>
            <ul className="peri-list">
              {Object.entries(p.io).map(([k, on]) => (
                <li key={k}><Light on={on} problem={IO_TEXT[k]?.problem} />{IO_TEXT[k]?.label ?? k}<span className="muted small"> · {on ? 'sim' : 'não'}</span></li>
              ))}
            </ul>
          </div>
          <div>
            <h4>Parâmetros</h4>
            <table className="peri-table">
              <tbody>
                {p.params.map((x) => (
                  <tr key={x.key}><td>{x.label}</td><td className="num">{fmtVal(x.value, x.unit)}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
          <div>
            <h4>Comunicação</h4>
            <table className="peri-table">
              <tbody>
                {p.host && <tr><td>Endereço</td><td className="num">{p.host}:{p.port}</td></tr>}
                <tr><td>Leituras sem erro</td><td className="num">{p.counters.leituras_ok ?? '—'}</td></tr>
                <tr><td>Erros de leitura</td><td className="num">{p.counters.erros ?? '—'}</td></tr>
                <tr><td>Última resposta do Shini</td><td className="num">{p.counters.segundos_desde_ultima_leitura == null ? '—' : `há ${p.counters.segundos_desde_ultima_leitura} s`}</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  )
}

/** Cards dos periféricos desta máquina (só aparecem se ela tiver algum cadastrado). */
export function PeripheralCards({ machineName, api }: { machineName: string; api: (path: string) => string }) {
  const data = usePoll<{ peripherals: PeripheralLive[] }>(api('/peripherals/live'), 3000).data
  const list = data?.peripherals ?? []
  if (list.length === 0) return null
  return <>{list.map((p) => <PeripheralCard key={p.id} p={p} machineName={machineName} />)}</>
}
