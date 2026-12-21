import { FileDown, FileSpreadsheet, FileText, LayoutDashboard } from 'lucide-react'
import { useState } from 'react'
import { MachineDashboard } from './MachineDashboard'
import type { Tokens } from './theme'

const PERIODS = [{ h: 8, label: '8 h' }, { h: 24, label: '24 h' }, { h: 24 * 7, label: '7 dias' }]

const REPORTS: { kind: string; title: string; what: string }[] = [
  { kind: 'resumo', title: 'Resumo', what: 'Peças, refugo, OEE e tempos do período.' },
  { kind: 'oee', title: 'OEE por dia ou turno', what: 'Disponibilidade, desempenho e qualidade de cada dia (ou turno).' },
  { kind: 'producao', title: 'Produção por hora', what: 'Peças produzidas em cada hora.' },
  { kind: 'motivos', title: 'Paradas por motivo', what: 'Tempo parado somado por motivo.' },
  { kind: 'paradas', title: 'Paradas', what: 'Cada parada com início, fim, duração, motivo e o que aconteceu.' },
  { kind: 'ordens', title: 'Ordens de produção', what: 'Planejado x produzido de cada ordem.' },
  { kind: 'parametros', title: 'Alteração de parâmetros', what: 'Ajustes feitos no painel (antes → depois).' },
  { kind: 'alarmes', title: 'Alarmes', what: 'Alarmes com início, fim e duração.' },
]

/** Exportar relatórios desta máquina: completo (Excel/PDF) ou um por vez (CSV/Excel/PDF). */
export function ReportsPage({ machineId, machineName, api, tokens }: { machineId: number; machineName: string; api: (path: string) => string; tokens: Tokens }) {
  const [hours, setHours] = useState(24)
  const [dash, setDash] = useState(false)
  const url = (kind: string, format: string) => api(`/export?kind=${kind}&format=${format}&hours=${hours}`)
  const link = (kind: string, format: 'csv' | 'xlsx' | 'pdf', label: string, primary = false) => (
    <a className={primary ? 'btn primary' : 'btn'} href={url(kind, format)} download>
      {format === 'pdf' ? <FileText size={14} aria-hidden="true" /> : format === 'xlsx' ? <FileSpreadsheet size={14} aria-hidden="true" /> : <FileDown size={14} aria-hidden="true" />}
      {label}
    </a>
  )

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h2>Relatórios</h2>
          <p>Relatórios de <b>{machineName}</b> para baixar e mandar ao gestor ou ao cliente. O Monitor guarda os últimos 7 dias
            de leituras (as ordens ficam guardadas sempre).</p>
        </div>
        <span className="spacer" />
        <div className="seg" role="group" aria-label="Período">
          {PERIODS.map((p) => (
            <button key={p.h} className={hours === p.h ? 'btn primary' : 'btn'} aria-pressed={hours === p.h} onClick={() => setHours(p.h)}>{p.label}</button>
          ))}
        </div>
      </div>

      <section className="panel">
        <div className="panel-head">
          <h3>Dashboard</h3>
          <span className="spacer" />
          <button className={dash ? 'btn' : 'btn primary'} aria-expanded={dash} onClick={() => setDash((v) => !v)}>
            <LayoutDashboard size={14} aria-hidden="true" />{dash ? 'Esconder dashboard' : 'Ver dashboard'}
          </button>
        </div>
        {dash
          ? <MachineDashboard machineId={machineId} hours={hours} tokens={tokens} />
          : <p className="muted small" style={{ margin: 0 }}>Os números do período em gráficos: peças, refugo, paradas por motivo e OEE.</p>}
      </section>

      <section className="panel">
        <div className="panel-head"><h3>Relatório completo</h3></div>
        <p className="muted small" style={{ margin: '0 0 10px' }}>Todos os relatórios abaixo num arquivo só: no Excel, uma aba para cada; no PDF, um documento para ler ou imprimir.</p>
        <span className="form-actions">
          {link('completo', 'xlsx', 'Baixar Excel', true)}
          {link('completo', 'pdf', 'Baixar PDF')}
        </span>
      </section>

      <section className="panel">
        <div className="panel-head"><h3>Um relatório por vez</h3></div>
        <ul className="report-list">
          {REPORTS.map((r) => (
            <li key={r.kind}>
              <div><b>{r.title}</b><span className="muted small"> · {r.what}</span></div>
              <span className="form-actions">
                {link(r.kind, 'csv', 'CSV')}
                {link(r.kind, 'xlsx', 'Excel')}
                {link(r.kind, 'pdf', 'PDF')}
              </span>
            </li>
          ))}
        </ul>
        <p className="muted small" style={{ margin: '8px 0 0' }}>O CSV abre direto no Excel em português (separador ";" e vírgula nos decimais).</p>
      </section>
    </div>
  )
}
