import { AlertTriangle, ArrowRight, EyeOff, Search, SlidersHorizontal } from 'lucide-react'
import { useState } from 'react'
import { ApiError, setParamIgnored, usePoll } from './api'
import type { ParamChanges } from './api'
import { dateTime } from './format'

const PERIODS = [{ h: 24, label: '24 h' }, { h: 24 * 7, label: '7 dias' }]

/** Histórico de ajustes feitos no painel: qual parâmetro, de quanto para quanto e quando. */
export function ParamsPage({ machineId, api }: { machineId: number; api: (path: string) => string }) {
  const [hours, setHours] = useState(24)
  const [q, setQ] = useState('')
  const { data, error, reload } = usePoll<ParamChanges>(api(`/param-changes?hours=${hours}`), 30000)
  const [showIgnored, setShowIgnored] = useState(false)
  const [err, setErr] = useState<string[]>([])
  const toggle = async (tag: string, ignored: boolean) => {
    setErr([])
    try { await setParamIgnored(machineId, tag, ignored); reload() } catch (e) { setErr(e instanceof ApiError ? e.messages : [String(e)]) }
  }
  const term = q.trim().toLowerCase()
  const list = (data?.changes ?? []).filter((c) => !term || c.label.toLowerCase().includes(term) || c.tag.toLowerCase().includes(term))

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h2>Histórico de parâmetros</h2>
          <p>Ajustes feitos no painel da máquina, com o valor de antes e o de depois. O CH Pulse compara as
            leituras completas (mais ou menos a cada minuto), então a hora pode ter até 1 min de diferença.</p>
        </div>
        <span className="spacer" />
        <div className="seg" role="group" aria-label="Período">
          {PERIODS.map((p) => (
            <button key={p.h} className={hours === p.h ? 'btn primary' : 'btn'} aria-pressed={hours === p.h} onClick={() => setHours(p.h)}>{p.label}</button>
          ))}
        </div>
      </div>

      {error && !data && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>Não consegui carregar o histórico. {error}</p></div>}
      {err.length > 0 && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>{err.join(' · ')}</p></div>}

      <section className="panel" aria-label="Alterações de parâmetros">
        <div className="panel-head">
          <h3>{data ? `${list.length} ${list.length === 1 ? 'alteração' : 'alterações'}` : 'Alterações'}</h3>
          <span className="spacer" />
          <label className="search">
            <Search size={14} aria-hidden="true" />
            <input aria-label="Filtrar parâmetro" placeholder="Filtrar parâmetro" value={q} onChange={(e) => setQ(e.target.value)} />
          </label>
        </div>
        {!data && !error && <p className="muted">Carregando…</p>}
        {data && list.length === 0 && (
          <p className="muted" style={{ margin: 0 }}>
            {term ? 'Nenhuma alteração com esse nome no período.' : 'Nenhum parâmetro foi alterado no período.'}
          </p>
        )}
        {list.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th scope="col">Quando</th><th scope="col">Parâmetro</th><th scope="col">Antes → depois</th><th scope="col">Ações</th></tr>
              </thead>
              <tbody>
                {list.map((c) => (
                  <tr key={c.id}>
                    <td className="num">{dateTime(c.ts)}</td>
                    <td><SlidersHorizontal size={13} aria-hidden="true" /> <b>{c.label}</b>{c.label !== c.tag && <span className="muted small"> · {c.tag}</span>}
                      {c.help && <div className="muted small">{c.help}</div>}</td>
                    <td className="num param-change"><span className="muted">{c.old}</span> <ArrowRight size={13} aria-label="para" /> <b>{c.new}</b></td>
                    <td>
                      <button className="btn link" title="Esconde esta variável do histórico (use se ela não for um ajuste)"
                        onClick={() => toggle(c.tag, true)}><EyeOff size={13} aria-hidden="true" />Não é parâmetro</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {data && data.ignored.length > 0 && (
        <section className="panel">
          <div className="panel-head">
            <h3>Variáveis escondidas ({data.ignored.length})</h3>
            <span className="spacer" />
            <button className="btn link" aria-expanded={showIgnored} onClick={() => setShowIgnored((x) => !x)}>{showIgnored ? 'Fechar' : 'Ver'}</button>
          </div>
          {showIgnored && (
            <ul className="reason-list">
              {data.ignored.map((i) => (
                <li key={i.tag}>
                  <span>{i.label}</span><span className="spacer" />
                  <button className="btn link" onClick={() => toggle(i.tag, false)}>Voltar a mostrar</button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  )
}
