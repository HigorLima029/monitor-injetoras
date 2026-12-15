import RFB from '@novnc/novnc/lib/rfb'
import { Expand, Eye, Hand, KeyRound, LockOpen, RefreshCw, ShieldCheck, ShieldOff, Shrink, Users } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { ApiError, authorizeSupport, endSupport, getJson, machineUrl, vncControl, type Support, type VncStatus } from './api'
import { isStaff, type Me } from './auth'

type Estado = 'conectando' | 'conectado' | 'erro'

/** Identificador desta aba no hub VNC (crypto.getRandomValues funciona mesmo em http na rede local). */
function novoSid(): string {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

/** Botão de tecla do painel: manda a tecla (com Ctrl, se pedir) direto pelo VNC. */
type TeclaPainel = { nome: string; rotulo: string; keysym: number; code: string; ctrl?: boolean }

/**
 * Beckhoff (XMold): cada tecla física de função é Ctrl + letra no CERHost.
 * Mesma ordem do teclado do painel: 1ª fileira Ctrl+Q..R, 2ª fileira Ctrl+A..F.
 */
const TECLAS_BECKHOFF: TeclaPainel[] = [
  ['q', 'Visão geral'], ['w', 'Molde'], ['e', 'Injeção'], ['r', 'Temperatura'],
  ['a', 'Extrator'], ['s', 'Núcleo'], ['d', 'Dosagem'], ['f', 'Ajustes'],
].map(([l, nome]) => ({ nome, rotulo: `Ctrl+${l.toUpperCase()}`, keysym: l.charCodeAt(0), code: `Key${l.toUpperCase()}`, ctrl: true }))

/**
 * B&R (Chen Hsong): pelo VNC o painel só aceita F1–F10, Home e PgUp (além de números, setas e Enter).
 * F1–F6 são as abas acima das teclas. F7 desliga o VNC e F8 não faz nada: ficam de fora.
 */
const F = (n: number) => ({ keysym: 0xffbe + n - 1, code: `F${n}`, rotulo: `F${n}` })
const TECLAS_BR: TeclaPainel[] = [
  { nome: 'Aba 1', ...F(1) }, { nome: 'Aba 2', ...F(2) }, { nome: 'Aba 3', ...F(3) },
  { nome: 'Aba 4', ...F(4) }, { nome: 'Aba 5', ...F(5) }, { nome: 'Aba 6', ...F(6) },
  { nome: 'Controle', ...F(9) }, { nome: 'Voltar', ...F(10) },
  { nome: 'Visão geral', rotulo: 'Home', keysym: 0xff50, code: 'Home' },
  { nome: 'Configurações', rotulo: 'PgUp', keysym: 0xff55, code: 'PageUp' },
]

function teclasDo(kind?: string): TeclaPainel[] {
  if (kind === 'ads') return TECLAS_BECKHOFF
  if (kind === 'em63') return TECLAS_BR
  return []
}
const XK_CONTROL_L = 0xffe3

type TecladoNavegador = { lock?: (teclas?: string[]) => Promise<void>; unlock?: () => void }
function teclado(): TecladoNavegador | undefined {
  return (navigator as Navigator & { keyboard?: TecladoNavegador }).keyboard
}

function mmss(segundos: number): string {
  const s = Math.max(0, Math.round(segundos))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

const hora = (ts: number) => new Date(ts * 1000).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })

/**
 * Tela ao vivo do painel pelo hub VNC do Monitor. Ninguém digita senha VNC: o papel vem do login.
 * O cliente só assiste e é quem autoriza o suporte remoto (30 min). A equipe assume o controle só
 * com essa autorização (máquina em preparação não precisa) e confirmando a própria senha a cada vez.
 * O servidor só repassa toques de quem está com o controle; os de todo o resto são descartados lá.
 */
export function TelaAoVivo({ me, machineId, machineName, kind, asClient = false }: {
  me: Me; machineId: number; machineName?: string; kind?: string; asClient?: boolean
}) {
  const alvo = useRef<HTMLDivElement>(null)
  const quadro = useRef<HTMLDivElement>(null)
  const [telaCheia, setTelaCheia] = useState(false)
  const [travaTeclado, setTravaTeclado] = useState(false)
  const rfb = useRef<RFB | null>(null)
  const [sid, setSid] = useState(novoSid)
  const [estado, setEstado] = useState<Estado>('conectando')
  const [detalhe, setDetalhe] = useState('')
  const [status, setStatus] = useState<VncStatus | null>(null)
  const [confirmar, setConfirmar] = useState(false)
  const [senha, setSenha] = useState('')
  const [codigo, setCodigo] = useState('')
  const [erroConfirmacao, setErroConfirmacao] = useState('')
  const [aviso, setAviso] = useState('')
  const [enviando, setEnviando] = useState(false)
  const [agora, setAgora] = useState(() => Date.now() / 1000)
  useEffect(() => {
    const id = window.setInterval(() => setAgora(Date.now() / 1000), 1000)
    return () => window.clearInterval(id)
  }, [])

  const sidAtual = useRef(sid)
  useEffect(() => {
    if (!alvo.current) return
    // Aba nova no hub: o que veio do status da conexão anterior não vale mais.
    sidAtual.current = sid
    setStatus(null)
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    setEstado('conectando')
    setDetalhe('')
    // O WebSocket é nosso (o noVNC aceita um já criado) para ler o motivo do fechamento.
    const q = `sid=${sid}${asClient ? '&as=cliente' : ''}`
    const ws = new WebSocket(`${proto}://${window.location.host}/ws/machines/${machineId}/vnc?${q}`, ['binary'])
    let motivo = ''
    ws.addEventListener('close', (e) => { motivo = e.reason })
    const r = new RFB(alvo.current, ws, { shared: true })
    r.viewOnly = true
    r.scaleViewport = true
    r.resizeSession = false
    r.background = 'transparent'
    r.addEventListener('connect', () => setEstado('conectado'))
    // o hub não pede senha (o papel vem do login): se pedir, é um servidor antigo ou outro serviço
    r.addEventListener('credentialsrequired', () => {
      setEstado('erro')
      setDetalhe('A tela pediu senha VNC, mas o Monitor não usa mais. Recarregue a página.')
      r.disconnect()
    })
    r.addEventListener('securityfailure', (e: Event) => {
      setEstado('erro')
      setDetalhe((e as CustomEvent).detail?.reason || 'O painel recusou a conexão.')
    })
    r.addEventListener('disconnect', (e: Event) => {
      const limpo = (e as CustomEvent).detail?.clean
      setEstado('erro')
      setDetalhe((d) => d || (motivo ? `A tela foi fechada pelo monitor: ${motivo}.`
        : limpo ? 'A conexão com o painel foi encerrada.' : 'Sem conexão com a Tela ao vivo.'))
    })
    rfb.current = r
    return () => {
      r.disconnect()
      rfb.current = null
    }
  }, [sid, machineId, asClient])

  const atualizar = useCallback(async () => {
    try {
      const novo = await getJson<VncStatus>(machineUrl(machineId, `/vnc/status?sid=${sid}`, asClient))
      if (sidAtual.current === sid) setStatus(novo)  // resposta de uma conexão anterior é ignorada
    } catch {
      /* a próxima rodada tenta de novo */
    }
  }, [sid, machineId, asClient])

  // Antes de conectar também se lê o status: na Beckhoff ele diz em que passo está a ponte do CERHost.
  useEffect(() => {
    if (estado !== 'conectado') fecharConfirmacao()
    void atualizar()
    const id = window.setInterval(atualizar, 2000)
    return () => window.clearInterval(id)
  }, [estado, atualizar])

  const ativo = estado === 'conectado'  // controle e papel só valem com a tela conectada
  const operando = ativo && status?.controller?.me === true
  useEffect(() => {
    if (!rfb.current) return
    rfb.current.viewOnly = !operando
    if (operando) rfb.current.focus()
  }, [operando])

  /** Manda a tecla direto para o painel (não passa pelo teclado do navegador). */
  const teclaPainel = (t: TeclaPainel) => {
    const r = rfb.current
    if (!r || !operando) return
    if (t.ctrl) r.sendKey(XK_CONTROL_L, 'ControlLeft', true)
    r.sendKey(t.keysym, t.code, true)
    r.sendKey(t.keysym, t.code, false)
    if (t.ctrl) r.sendKey(XK_CONTROL_L, 'ControlLeft', false)
    r.focus()
  }
  const teclas = teclasDo(kind)

  // Tela cheia + trava de teclado (Chrome/Edge): aí até Ctrl+W vai para o painel. Segure Esc para sair.
  const alternarTelaCheia = async () => {
    if (document.fullscreenElement) {
      await document.exitFullscreen().catch(() => undefined)
      return
    }
    try {
      await quadro.current?.requestFullscreen()
    } catch {
      setAviso('O navegador não deixou abrir em tela cheia.')
      return
    }
    try {
      await teclado()?.lock?.()
      setTravaTeclado(Boolean(teclado()?.lock))
    } catch {
      setTravaTeclado(false)
    }
    rfb.current?.focus()
  }
  useEffect(() => {
    const mudou = () => {
      const cheia = document.fullscreenElement === quadro.current && quadro.current !== null
      setTelaCheia(cheia)
      if (!cheia) {
        teclado()?.unlock?.()
        setTravaTeclado(false)
      }
    }
    document.addEventListener('fullscreenchange', mudou)
    return () => {
      document.removeEventListener('fullscreenchange', mudou)
      teclado()?.unlock?.()
    }
  }, [])

  function fecharConfirmacao() {
    setConfirmar(false)
    setSenha('')
    setCodigo('')
    setErroConfirmacao('')
  }

  /** Assumir pede a própria senha (e o código do 2º fator, se a pessoa usa) a cada vez. */
  const assumir = async (ev: FormEvent) => {
    ev.preventDefault()
    if (!senha) { setErroConfirmacao('Digite a sua senha do Monitor.'); return }
    if (me.has_totp && !/^\d{6}$/.test(codigo)) { setErroConfirmacao('Digite o código de 6 números do app autenticador.'); return }
    setEnviando(true)
    setErroConfirmacao('')
    try {
      await vncControl(machineId, { sid, action: 'take', password: senha, ...(me.has_totp ? { code: codigo } : {}) })
      fecharConfirmacao()
      await atualizar()
    } catch (e) {
      setSenha('')
      setCodigo('')
      setErroConfirmacao(e instanceof ApiError ? e.messages.join(' ') : 'Sem resposta do servidor.')
    } finally {
      setEnviando(false)
    }
  }

  const devolver = async () => {
    setEnviando(true)
    setAviso('')
    try {
      await vncControl(machineId, { sid, action: 'release' })
      await atualizar()
    } catch (e) {
      setAviso(e instanceof ApiError ? e.messages.join(' ') : 'Sem resposta do servidor.')
    } finally {
      setEnviando(false)
    }
  }

  /** Autorizar / encerrar o suporte (cliente; a conta mãe só em nome do cliente, com motivo). */
  const suporte = async (fn: () => Promise<unknown>) => {
    setEnviando(true)
    setAviso('')
    try {
      await fn()
      await atualizar()
      return true
    } catch (e) {
      setAviso(e instanceof ApiError ? e.messages.join(' ') : 'Sem resposta do servidor.')
      return false
    } finally {
      setEnviando(false)
    }
  }

  const reconectar = useCallback(() => setSid(novoSid()), [])

  // Beckhoff: enquanto a ponte não conecta, o estado dela explica melhor que o erro genérico de VNC.
  const ponte = status?.bridge && status.bridge.state !== 'connected' ? status.bridge : null
  const ponteFalhou = ponte?.state === 'missing' || ponte?.state === 'error'
  const ponteTexto = !ponte ? '' : ponteFalhou
    ? (ponte.error || 'Não foi possível abrir a tela da Beckhoff.')
    : ponte.state === 'connecting' ? 'Conectando ao painel…' : 'Abrindo a tela da Beckhoff…'
  const ponteOk = status?.bridge?.state === 'connected'
  // 'stopped' também pode ficar assim para sempre (ex.: ponte desligada): oferece tentar de novo.
  const ponteTentar = ponteFalhou || ponte?.state === 'stopped'
  // O erro só conta como "ponte não estava pronta" se ele aconteceu com a ponte fora do ar; então,
  // quando ela ficar pronta, tenta de novo sozinho. Outros erros (senha errada...) ficam na tela.
  const erroPorPonte = useRef(false)
  useEffect(() => {
    if (estado !== 'erro') { erroPorPonte.current = false; return }
    if (ponte) erroPorPonte.current = true
    else if (ponteOk && erroPorPonte.current) {
      erroPorPonte.current = false
      reconectar()
    }
  }, [ponte, ponteOk, estado, reconectar])

  const outro = ativo && status?.controller && !status.controller.me ? status.controller : null
  const podeOperar = ativo && status?.role === 'control' && status.control_available
  const sup: Support | undefined = status?.support
  const precisaAutorizacao = !!sup?.needed && !sup.active
  const souCliente = me.role === 'cliente'

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h2>Tela ao vivo{machineName && <> · {machineName}</>}</h2>
          <p>{souCliente || asClient
            ? 'A tela real da IHM, ao vivo. Você assiste; para a Chen Hsong operar o painel de longe, autorize o suporte abaixo.'
            : 'A tela real da IHM, ao vivo. Para operar, a máquina do cliente precisa da autorização dele, e você confirma a sua senha.'}</p>
        </div>
        <span className="spacer" />
        {status && ativo && (
          <span className="live-flag" title="Pessoas assistindo agora">
            <Users size={16} aria-hidden="true" /> {status.viewers} assistindo
          </span>
        )}
        {!operando && (
          <span className="live-flag"><Eye size={16} aria-hidden="true" /> Somente visualização</span>
        )}
        {podeOperar && !operando && !outro && !confirmar && (
          <button className="btn primary" onClick={() => setConfirmar(true)} disabled={enviando || precisaAutorizacao}
            title={precisaAutorizacao ? 'Aguardando autorização do cliente' : undefined}>
            <Hand size={16} aria-hidden="true" /> Assumir controle
          </button>
        )}
        <button className="btn" onClick={reconectar}><RefreshCw size={16} aria-hidden="true" /> Reconectar</button>
      </div>

      {sup && (
        <SupportCard sup={sup} agora={agora} me={me} asClient={asClient} enviando={enviando}
          onAuthorize={() => suporte(() => authorizeSupport(machineId))}
          onEnd={() => suporte(() => endSupport(machineId))}
          onBehalf={(reason) => suporte(() => authorizeSupport(machineId, { on_behalf: true, reason }))} />
      )}

      {confirmar && (
        <form className="vnc-bar warn confirm-take" role="dialog" aria-label="Confirmar controle" onSubmit={assumir} noValidate>
          <p style={{ margin: 0, flexBasis: '100%' }}>
            Ao assumir, seus cliques e teclas vão para a máquina. Só opere com alguém acompanhando no local.
            Confirme que é você:
          </p>
          <label className="field">Sua senha do Monitor
            <input type="password" autoComplete="current-password" autoFocus value={senha} onChange={(e) => setSenha(e.target.value)} />
          </label>
          {me.has_totp && (
            <label className="field">Código do autenticador
              <input inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={codigo}
                onChange={(e) => setCodigo(e.target.value.replace(/\D/g, ''))} />
            </label>
          )}
          <span className="spacer" />
          <button type="submit" className="btn primary" disabled={enviando}>
            <Hand size={16} aria-hidden="true" /> {enviando ? 'Conferindo…' : 'Assumir controle da máquina'}
          </button>
          <button type="button" className="btn" onClick={fecharConfirmacao}>Cancelar</button>
          {erroConfirmacao && <p className="field-error" role="alert" style={{ margin: 0, flexBasis: '100%' }}>{erroConfirmacao}</p>}
          <p className="muted small" style={{ margin: 0, flexBasis: '100%' }}>A senha só confere quem você é: não fica guardada no navegador.</p>
        </form>
      )}
      {operando && status?.controller && (
        <div className="vnc-bar warn" role="status">
          <Hand size={18} aria-hidden="true" />
          <span>
            <b>Você está operando a máquina.</b> Cliques e teclas vão para o painel. Sem uso, volta para
            visualização em {mmss(status.controller.seconds_left)}.
            {sup?.active && sup.expires && <> A autorização do cliente termina às {hora(sup.expires)} ({mmss(sup.expires - agora)}).</>}
          </span>
          <span className="spacer" />
          <button className="btn" onClick={() => void devolver()} disabled={enviando}>
            <LockOpen size={16} aria-hidden="true" /> Devolver controle
          </button>
        </div>
      )}
      {outro && (
        <div className="vnc-bar" role="status">
          <Hand size={18} aria-hidden="true" />
          <span>Em operação por <b>{outro.label ?? 'outro técnico'}</b>. Você continua vendo a tela, sem mexer.</span>
        </div>
      )}
      {aviso && <div className="vnc-bar" role="alert">{aviso}</div>}

      <div ref={quadro} className={`vnc-quadro${telaCheia ? ' cheia' : ''}`}>
      <div className="vnc-tools">
        {teclas.length > 0 && status?.role === 'control' && (
          <div className={`panel-keys${teclas.length > 8 ? ' cinco' : ''}`} role="group" aria-label="Teclas do painel">
            {teclas.map((t) => (
              <button key={t.code} className="btn panel-key" disabled={!operando}
                title={operando ? `${t.rotulo} no painel` : 'Assuma o controle para usar as teclas do painel'}
                onClick={() => teclaPainel(t)}>
                <span>{t.nome}</span><kbd>{t.rotulo}</kbd>
              </button>
            ))}
          </div>
        )}
        <span className="spacer" />
        {telaCheia && (
          <span className="muted small">
            {travaTeclado ? 'Teclado preso no painel. Para sair, segure Esc.' : 'Para sair, aperte Esc. Neste navegador, Ctrl+W e parecidos continuam com o navegador: use os botões.'}
          </span>
        )}
        <button className="btn" onClick={() => void alternarTelaCheia()}>
          {telaCheia ? <><Shrink size={16} aria-hidden="true" /> Sair da tela cheia</> : <><Expand size={16} aria-hidden="true" /> Tela cheia</>}
        </button>
      </div>
      <div className={`panel vnc-panel${operando ? ' operando' : ''}`}>
        {ponte && estado !== 'conectado' && estado !== 'erro' && (
          ponteTentar ? (
            <div className="vnc-overlay" role="alert">
              <p>{ponteTexto}</p>
              <button className="btn" onClick={reconectar}><RefreshCw size={16} aria-hidden="true" /> Tentar de novo</button>
            </div>
          ) : <div className="vnc-overlay muted" role="status">{ponteTexto}</div>
        )}
        {!ponte && estado === 'conectando' && <div className="vnc-overlay muted">Conectando ao painel…</div>}
        {estado === 'erro' && (
          <div className="vnc-overlay" role="alert">
            <p>{ponteFalhou ? ponteTexto : detalhe || 'Não foi possível abrir a tela.'}</p>
            {!ponte && (isStaff(me) && !asClient
              ? <p className="muted small">Confira se o painel está ligado, se a porta VNC responde e as senhas no cadastro da máquina (página Máquinas).</p>
              : <p className="muted small">Se continuar assim, avise a Chen Hsong.</p>)}
            <button className="btn" onClick={reconectar}><RefreshCw size={16} aria-hidden="true" /> Tentar de novo</button>
          </div>
        )}
        <div ref={alvo} className="vnc-screen" aria-label="Tela do painel" />
      </div>
      </div>
    </div>
  )
}

/**
 * Autorização de suporte remoto. Cliente: autoriza por 30 min e encerra quando quiser. Equipe:
 * vê se há autorização; a conta mãe pode autorizar em nome do cliente (contingência, com motivo,
 * que fica destacado no registro e aparece para o cliente).
 */
function SupportCard({ sup, agora, me, asClient, enviando, onAuthorize, onEnd, onBehalf }: {
  sup: Support; agora: number; me: Me; asClient: boolean; enviando: boolean
  onAuthorize: () => void; onEnd: () => void; onBehalf: (reason: string) => Promise<boolean>
}) {
  const [emNome, setEmNome] = useState(false)
  const [motivo, setMotivo] = useState('')
  if (!sup.needed) return null  // em preparação: não precisa de autorização
  const cliente = me.role === 'cliente'
  const restante = sup.expires ? Math.max(0, sup.expires - agora) : 0
  const ativo = sup.active && restante > 0

  if (ativo) {
    return (
      <div className={`vnc-bar support on${sup.on_behalf ? ' behalf' : ''}`} role="status">
        <ShieldCheck size={18} aria-hidden="true" />
        <span>
          {sup.on_behalf
            ? <><b>Suporte autorizado pela Chen Hsong em nome {cliente ? 'da sua empresa' : 'do cliente'}</b> ({sup.by_name}). Motivo: <b>{sup.reason}</b>.</>
            : <><b>Suporte remoto autorizado</b>{!cliente && sup.by_name ? <> por {sup.by_name}</> : null}.</>}
          {' '}Até {hora(sup.expires!)} (faltam {mmss(restante)}).
        </span>
        <span className="spacer" />
        {(cliente || (me.role === 'mae' && !asClient)) && (
          <button className="btn" onClick={onEnd} disabled={enviando}>
            <ShieldOff size={16} aria-hidden="true" /> Encerrar agora
          </button>
        )}
      </div>
    )
  }

  if (cliente) {
    return (
      <div className="vnc-bar support" role="region" aria-label="Autorização de suporte">
        <ShieldCheck size={18} aria-hidden="true" />
        <span>Para a Chen Hsong operar este painel de longe, autorize o suporte remoto. Você pode encerrar quando quiser, e tudo fica registrado.</span>
        <span className="spacer" />
        <button className="btn primary" onClick={onAuthorize} disabled={enviando}>
          <ShieldCheck size={16} aria-hidden="true" /> Autorizar suporte remoto por 30 min
        </button>
      </div>
    )
  }
  if (asClient) {
    return <div className="vnc-bar support" role="status"><span>O cliente vê aqui o botão <b>Autorizar suporte remoto por 30 min</b>.</span></div>
  }
  return (
    <div className="vnc-bar support" role="region" aria-label="Autorização de suporte">
      <KeyRound size={18} aria-hidden="true" />
      <span>Aguardando autorização do cliente para operar. Ele autoriza nesta mesma tela.</span>
      <span className="spacer" />
      {me.role === 'mae' && !emNome && (
        <button className="btn" onClick={() => setEmNome(true)}>Autorizar em nome do cliente…</button>
      )}
      {me.role === 'mae' && emNome && (
        <form className="behalf-form" onSubmit={async (e) => {
          e.preventDefault()
          if (!motivo.trim()) return
          if (await onBehalf(motivo.trim())) { setEmNome(false); setMotivo('') }
        }}>
          <label className="field">Motivo (o cliente vê e fica destacado no registro)
            <input autoFocus value={motivo} maxLength={300} onChange={(e) => setMotivo(e.target.value)} />
          </label>
          <button type="submit" className="btn primary" disabled={enviando || !motivo.trim()}>Autorizar por 30 min</button>
          <button type="button" className="btn" onClick={() => { setEmNome(false); setMotivo('') }}>Cancelar</button>
        </form>
      )}
    </div>
  )
}
