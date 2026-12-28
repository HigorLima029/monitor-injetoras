import { FileText, Loader2, Mic, PlayCircle, Send, Sparkles, Square, Trash2, Volume2, VolumeX } from 'lucide-react'
import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import { ApiError, askAssistant, libLink, transcribeAudio, usePoll, type ChenPanel, type LibSource, type ServiceSource } from './api'
import { FactoryDashboard } from './FactoryDashboard'
import { FreeChart } from './FreeChart'
import { MachineDashboard } from './MachineDashboard'
import { micSupported, useRecorder, useSpeaker } from './useVoice'

interface Msg { role: 'user' | 'assistant'; content: string; tools?: string[]; fontes?: LibSource[]; paineis?: ChenPanel[]; servicos?: ServiceSource[]; error?: boolean; voice?: boolean; provider?: string; at?: number }

// Histórico da conversa, por máquina, guardado no navegador (sobrevive a trocar de tela e recarregar).
// Quando houver login, passa para o servidor, por usuário.
const HIST_MAX = 80
// conversa guardada por usuário e por máquina: num computador dividido, um não vê a conversa do outro
const histKey = (userId: number, machineId: number | null | undefined) => `chen.historico.${userId}.${machineId ?? 'sem-maquina'}`
function lerHistorico(key: string): Msg[] {
  try {
    const v = JSON.parse(localStorage.getItem(key) || '[]')
    return Array.isArray(v) ? v.filter((m) => m && typeof m.content === 'string' && (m.role === 'user' || m.role === 'assistant')) : []
  } catch { return [] }
}
function salvarHistorico(key: string, msgs: Msg[]) {
  try {
    if (msgs.length) localStorage.setItem(key, JSON.stringify(msgs.slice(-HIST_MAX)))
    else localStorage.removeItem(key)
  } catch { /* navegador sem armazenamento: a conversa vale só enquanto a tela estiver aberta */ }
}
function rotuloDia(ts: number) {
  const d = new Date(ts)
  const hoje = new Date()
  const ontem = new Date(); ontem.setDate(hoje.getDate() - 1)
  if (d.toDateString() === hoje.toDateString()) return 'Hoje'
  if (d.toDateString() === ontem.toDateString()) return 'Ontem'
  return d.toLocaleDateString('pt-BR', { weekday: 'short', day: '2-digit', month: '2-digit' })
}
const hora = (ts?: number) => (ts ? new Date(ts).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' }) : '')
interface Status { configured: boolean; provider: string; model: string; providers?: string[]; voice?: boolean; tools: string[]; knowledge?: string[]; limit_per_day?: number; used_today?: number | null }

const VOZ_KEY = 'chen.voz'
const lerVozSalva = () => { try { return localStorage.getItem(VOZ_KEY) !== 'off' } catch { return true } }

const TOOL_TEXT: Record<string, string> = {
  estado_atual: 'estado agora', producao: 'produção', paradas: 'paradas', oee: 'OEE', ordens: 'ordens',
  alarmes: 'alarmes', parametros_alterados: 'parâmetros', perifericos: 'periféricos',
  manual_chen_hsong: 'manuais Chen Hsong', mostrar_dashboard: 'dashboard', mostrar_grafico: 'gráfico', mostrar_dashboard_fabrica: 'dashboard da fábrica',
  comparar_maquinas: 'comparação das máquinas',
  servicos_anteriores: 'serviços anteriores',
  manuais_e_videos: 'manuais e vídeos do painel',
}

const SUGESTOES = [
  'Como está a máquina agora?',
  'Me mostra o dashboard das últimas 24 horas',
  'Gráfico de peças por hora: hoje x ontem',
  'Dashboard da fábrica dos últimos 7 dias',
  'Quanto produziu nas últimas 8 horas?',
  'Qual motivo mais parou a máquina hoje?',
  'Qual o OEE do turno e onde está a maior perda?',
  'A ordem atual termina hoje?',
  'O Shini teve falta de material hoje?',
  'Qual máquina rendeu mais e qual rendeu menos nos últimos 7 dias?',
  'O que significa o alarme 9 da B&R SmartMold 9?',
  'Qual a força de fechamento da JM208 MK6 PRO?',
  'Como ajusto a baixa pressão e a segurança do molde?',
]

/** Senhora Chen: perguntas sobre esta máquina (e comparação com as outras que a pessoa vê). Só leitura. */
export function SenhoraChenPage({ machineName, machineId, userId }: { machineName: string | null; machineId: number | null; userId: number }) {
  const { data: status, reload: reloadStatus } = usePoll<Status>('/api/assistant/status', 60000)
  const key = histKey(userId, machineId)
  const [msgs, setMsgsState] = useState<Msg[]>(() => lerHistorico(key))
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [notice, setNotice] = useState('')
  const [vozLigada, setVozLigada] = useState(lerVozSalva)
  const endRef = useRef<HTMLDivElement>(null)
  const speaker = useSpeaker()

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [msgs, busy])

  // Toda mudança vai também para o navegador. Se a pessoa sair da tela antes da resposta chegar,
  // a resposta é salva mesmo assim e aparece quando ela voltar.
  const msgsRef = useRef(msgs)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const setMsgs = useCallback((next: Msg[] | ((cur: Msg[]) => Msg[])) => {
    const value = typeof next === 'function' ? next(msgsRef.current) : next
    msgsRef.current = value
    salvarHistorico(key, value)
    if (mounted.current) setMsgsState(value)
  }, [key])

  const ask = async (q: string, voice = false) => {
    const question = q.trim()
    if (!question || busy) return
    speaker.silence()
    setNotice('')
    const cur0 = msgsRef.current
    const history = [...cur0.filter((m) => !m.error), { role: 'user' as const, content: question }]
    setMsgs([...cur0, { role: 'user', content: question, voice, at: Date.now() }])
    setText('')
    setBusy(true)
    try {
      const r = await askAssistant(history.map(({ role, content }) => ({ role, content })), machineId)
      setMsgs((cur) => [...cur, { role: 'assistant', content: r.reply, tools: r.tools_used, fontes: r.fontes, paineis: r.paineis, servicos: r.servicos, provider: r.provider, at: Date.now() }])
      if (voice && vozLigada && mounted.current) speaker.speak(r.reply)
      if (status?.limit_per_day) reloadStatus()
    } catch (err) {
      const msg = err instanceof ApiError ? err.message : 'Não consegui falar com a Senhora Chen agora.'
      setMsgs((cur) => [...cur, { role: 'assistant', content: msg, error: true, at: Date.now() }])
    } finally {
      if (mounted.current) setBusy(false)
    }
  }
  const askRef = useRef(ask)
  askRef.current = ask

  const onAudio = useCallback(async (audio: Blob) => {
    setTranscribing(true)
    try {
      const said = await transcribeAudio(audio)
      if (said) void askRef.current(said, true)
      else setNotice('Não entendi o que foi falado. Tente de novo, mais perto do microfone.')
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : 'Não consegui transformar a voz em texto agora.')
    } finally {
      setTranscribing(false)
    }
  }, [])
  const recorder = useRecorder(onAudio, setNotice)
  const toggleMic = () => {
    if (recorder.recording) { recorder.stop(); return }
    speaker.silence()
    setNotice('')
    void recorder.start()
  }
  const toggleVoz = () => {
    const v = !vozLigada
    setVozLigada(v)
    if (!v) speaker.silence()
    try { localStorage.setItem(VOZ_KEY, v ? 'on' : 'off') } catch { /* sem armazenamento: vale só nesta aba */ }
  }
  const canVoice = status?.configured && status.voice
  const micOk = micSupported()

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
          <p className="muted small">
            {machineName
              ? <>Pergunte sobre a produtividade de <b>{machineName}</b>.</>
              : <>Pergunte sobre a fábrica toda (dashboard da fábrica, comparar máquinas) ou tire dúvidas técnicas. Para os dados de uma máquina, escolha a máquina acima.</>}
            {' '}Ela só lê os dados do Monitor, nunca mexe na máquina.
            {status?.limit_per_day ? ` Hoje: ${status.used_today ?? 0} de ${status.limit_per_day} perguntas.` : ''}</p>
        </div>
        <span className="spacer" />
        {speaker.supported && (
          <button className="btn" onClick={toggleVoz} aria-pressed={vozLigada}
            title={vozLigada ? 'Respostas a perguntas faladas são lidas em voz alta' : 'Leitura em voz alta desligada'}>
            {vozLigada ? <Volume2 size={14} aria-hidden="true" /> : <VolumeX size={14} aria-hidden="true" />}
            {vozLigada ? 'Voz ligada' : 'Voz desligada'}
          </button>
        )}
        {msgs.length > 0 && (
          <button className="btn" onClick={() => setMsgs([])} disabled={busy}><Trash2 size={14} aria-hidden="true" />Nova conversa</button>
        )}
      </header>

      {status && !status.configured && (
        <p className="chen-warn">
          A Senhora Chen ainda não está configurada. No arquivo <code>.env</code> do servidor, coloque <code>OPENAI_API_KEY=</code> ou
          <code>GROQ_API_KEY=</code> com a chave e reinicie o Monitor.
        </p>
      )}

      <div className="chen-log" role="log" aria-live="polite">
        {msgs.length === 0 && (
          <div className="chen-empty">
            <p>Olá! Sou a Senhora Chen. Posso responder sobre produção, paradas, OEE, ordens, alarmes e parâmetros desta máquina, comparar com as suas outras máquinas, e tirar dúvidas técnicas pelos manuais Chen Hsong e pelos manuais e vídeos de treinamento do painel.</p>
            <div className="chen-sugs">
              {SUGESTOES.map((s) => (
                <button key={s} className="chip-btn" onClick={() => void ask(s)} disabled={busy || status?.configured === false}>{s}</button>
              ))}
            </div>
          </div>
        )}
        {msgs.map((m, i) => {
          const prev = msgs[i - 1]
          const novoDia = !!m.at && (!prev?.at || new Date(prev.at).toDateString() !== new Date(m.at).toDateString())
          return (
          <Fragment key={i}>
          {novoDia && <div className="chen-dia" role="separator"><span>{rotuloDia(m.at!)}</span></div>}
          <div className={`chen-msg ${m.role}${m.error ? ' error' : ''}`} title={hora(m.at)}>
            <div className="chen-bubble">{m.content}</div>
            {m.paineis?.map((pn, j) => pn.tipo === 'dashboard'
              ? <MachineDashboard key={j} machineId={pn.machine_id} hours={pn.horas} compact />
              : pn.tipo === 'grafico' ? <FreeChart key={j} machineId={pn.machine_id} hours={pn.horas} vars={pn.variaveis} compare={pn.comparar} />
              : pn.tipo === 'fabrica' && <FactoryDashboard key={j} period={pn.periodo} />)}
            {m.fontes && m.fontes.length > 0 && (
              <div className="chen-fontes">
                {m.fontes.map((f) => (
                  <a key={`${f.id}-${f.segundos ?? f.pagina ?? ''}`} className="chip-btn" href={machineId != null ? libLink(machineId, f) : undefined}>
                    {f.tipo === 'video' ? <PlayCircle size={14} aria-hidden="true" /> : <FileText size={14} aria-hidden="true" />}
                    {f.tipo === 'video' ? 'Assistir' : 'Abrir'}: {f.titulo}{f.minuto ? ` · ${f.minuto}` : f.pagina ? ` · p. ${f.pagina}` : ''}
                  </a>
                ))}
              </div>
            )}
            {m.servicos && m.servicos.length > 0 && (
              <details className="chen-servicos small">
                <summary>Serviços parecidos consultados ({m.servicos.length}) · só a equipe vê</summary>
                <ul>
                  {m.servicos.map((s) => {
                    const txt = [s.data.split('-').reverse().join('/'), s.tipo, s.cliente, s.tecnico].filter(Boolean).join(' · ')
                    return <li key={s.task_id}>{/^https:\/\//.test(s.url) ? <a href={s.url} target="_blank" rel="noreferrer">{txt}</a> : txt}</li>
                  })}
                </ul>
              </details>
            )}
            {m.role === 'user' && (m.voice || m.at) && <span className="muted small">{[m.voice && 'falado', hora(m.at)].filter(Boolean).join(' · ')}</span>}
            {m.role === 'assistant' && !m.error && (
              <span className="chen-meta muted small">
                {m.tools && m.tools.length > 0 && <>Consultou: {[...new Set(m.tools)].map((t) => TOOL_TEXT[t] ?? t).join(', ')}</>}
                {speaker.supported && (
                  <button className="chen-ouvir" onClick={() => (speaker.speaking ? speaker.silence() : speaker.speak(m.content))}
                    aria-label={speaker.speaking ? 'Parar a leitura' : 'Ouvir esta resposta'} title={speaker.speaking ? 'Parar a leitura' : 'Ouvir esta resposta'}>
                    {speaker.speaking ? <Square size={12} aria-hidden="true" /> : <Volume2 size={13} aria-hidden="true" />}
                  </button>
                )}
              </span>
            )}
          </div>
          </Fragment>
          )
        })}
        {recorder.recording && <div className="chen-msg user"><div className="chen-bubble chen-rec"><span className="chen-dot" aria-hidden="true" />Ouvindo… clique no quadrado para enviar</div></div>}
        {transcribing && <div className="chen-msg user"><div className="chen-bubble muted">Entendendo o áudio…</div></div>}
        {busy && <div className="chen-msg assistant"><div className="chen-bubble muted">Consultando os dados…</div></div>}
        <div ref={endRef} />
      </div>

      <form className="chen-form" onSubmit={submit}>
        <label className="sr-only" htmlFor="chen-q">Pergunta para a Senhora Chen</label>
        <textarea id="chen-q" rows={2} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey}
          maxLength={1500} placeholder="Ex.: quanto tempo a máquina ficou parada hoje?" disabled={status?.configured === false} />
        {canVoice && (
          <button type="button" className={`btn chen-mic${recorder.recording ? ' on' : ''}`} onClick={toggleMic}
            disabled={busy || transcribing || !micOk}
            aria-label={recorder.recording ? 'Parar e enviar a pergunta falada' : 'Perguntar por voz'}
            title={!micOk ? 'O microfone só funciona com o Monitor aberto em https ou em localhost'
              : recorder.recording ? 'Parar e enviar' : 'Perguntar por voz'}>
            {transcribing ? <Loader2 size={16} className="spin" aria-hidden="true" />
              : recorder.recording ? <Square size={16} aria-hidden="true" /> : <Mic size={16} aria-hidden="true" />}
          </button>
        )}
        <button className="btn primary" type="submit" disabled={busy || !text.trim() || status?.configured === false}>
          <Send size={14} aria-hidden="true" />Perguntar
        </button>
      </form>
      {notice && <p className="chen-warn" role="status">{notice}</p>}
      {canVoice && !micOk && (
        <p className="muted small chen-foot">Para perguntar por voz, abra o Monitor em <code>localhost</code> ou por https; em outro endereço o navegador bloqueia o microfone.</p>
      )}
      {status?.configured && (
        <p className="muted small chen-foot">
          {status.knowledge && status.knowledge.length > 0 && <>Consulta {status.knowledge.length} manuais e catálogos. </>}
          Respostas podem errar; confira os números nas telas do CH Pulse.
        </p>
      )}
    </section>
  )
}
