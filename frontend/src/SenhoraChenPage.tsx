import { Send, Sparkles, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import { ApiError, askAssistant, usePoll } from './api'

interface Msg { role: 'user' | 'assistant'; content: string; tools?: string[]; error?: boolean }
interface Status { configured: boolean; provider: string; model: string; tools: string[] }

const TOOL_TEXT: Record<string, string> = {
  estado_atual: 'estado agora', producao: 'produção', paradas: 'paradas', oee: 'OEE', ordens: 'ordens',
  alarmes: 'alarmes', parametros_alterados: 'parâmetros', perifericos: 'periféricos',
}

const SUGESTOES = [
  'Como está a máquina agora?',
  'Quanto produziu nas últimas 8 horas?',
  'Qual motivo mais parou a máquina hoje?',
  'Qual o OEE do turno e onde está a maior perda?',
  'A ordem atual termina hoje?',
  'O Shini teve falta de material hoje?',
]

/** Senhora Chen (teste): perguntas sobre a máquina aberta. Só leitura. */
export function SenhoraChenPage({ machineName }: { machineName: string }) {
  const status = usePoll<Status>('/api/assistant/status', 60000).data
  const [msgs, setMsgs] = useState<Msg[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const endRef = useRef<HTMLDivElement>(null)

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [msgs, busy])

  const ask = async (q: string) => {
    const question = q.trim()
    if (!question || busy) return
    const history = [...msgs.filter((m) => !m.error), { role: 'user' as const, content: question }]
    setMsgs([...msgs, { role: 'user', content: question }])
    setText('')
    setBusy(true)
    try {
      const r = await askAssistant(history.map(({ role, content }) => ({ role, content })))
      setMsgs((cur) => [...cur, { role: 'assistant', content: r.reply, tools: r.tools_used }])
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : 'Não consegui falar com a Senhora Chen agora.'
      setMsgs((cur) => [...cur, { role: 'assistant', content: msg, error: true }])
    } finally {
      setBusy(false)
    }
  }
  const submit = (e: FormEvent) => { e.preventDefault(); void ask(text) }
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void ask(text) }
  }

  return (
    <section className="panel chen" aria-label="Senhora Chen">
      <header className="chen-head">
        <span className="chen-avatar" aria-hidden="true"><Sparkles size={22} /></span>
        <div>
          <h2 className="chen-title">Senhora Chen <span className="chen-beta">teste</span></h2>
          <p className="muted small">Pergunte sobre a produtividade de <b>{machineName}</b>. Ela só lê os dados do Monitor, nunca mexe na máquina.</p>
        </div>
        <span className="spacer" />
        {msgs.length > 0 && (
          <button className="btn" onClick={() => setMsgs([])} disabled={busy}><Trash2 size={14} aria-hidden="true" />Nova conversa</button>
        )}
      </header>

      {status && !status.configured && (
        <p className="chen-warn">
          A Senhora Chen ainda não está configurada. No arquivo <code>.env</code> do servidor, coloque <code>IA_API_KEY=</code> com a
          chave do Groq (console.groq.com) e reinicie o Monitor.
        </p>
      )}

      <div className="chen-log" role="log" aria-live="polite">
        {msgs.length === 0 && (
          <div className="chen-empty">
            <p>Olá! Sou a Senhora Chen. Posso responder sobre produção, paradas, OEE, ordens, alarmes, parâmetros e periféricos da máquina aberta.</p>
            <div className="chen-sugs">
              {SUGESTOES.map((s) => (
                <button key={s} className="chip-btn" onClick={() => void ask(s)} disabled={busy || status?.configured === false}>{s}</button>
              ))}
            </div>
          </div>
        )}
        {msgs.map((m, i) => (
          <div key={i} className={`chen-msg ${m.role}${m.error ? ' error' : ''}`}>
            <div className="chen-bubble">{m.content}</div>
            {m.tools && m.tools.length > 0 && (
              <span className="muted small">Consultou: {[...new Set(m.tools)].map((t) => TOOL_TEXT[t] ?? t).join(', ')}</span>
            )}
          </div>
        ))}
        {busy && <div className="chen-msg assistant"><div className="chen-bubble muted">Consultando os dados…</div></div>}
        <div ref={endRef} />
      </div>

      <form className="chen-form" onSubmit={submit}>
        <label className="sr-only" htmlFor="chen-q">Pergunta para a Senhora Chen</label>
        <textarea id="chen-q" rows={2} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey}
          maxLength={1500} placeholder="Ex.: quanto tempo a máquina ficou parada hoje?" disabled={status?.configured === false} />
        <button className="btn primary" type="submit" disabled={busy || !text.trim() || status?.configured === false}>
          <Send size={14} aria-hidden="true" />Perguntar
        </button>
      </form>
      {status?.configured && <p className="muted small chen-foot">IA: {status.provider} · {status.model}. Respostas podem errar; confira os números nas telas do Monitor.</p>}
    </section>
  )
}
