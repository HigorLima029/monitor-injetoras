import { AlertTriangle, Captions, Download, FileText, Loader2, Pencil, PlayCircle, RefreshCw, Trash2, Upload, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import {
  ApiError, deleteLibItem, getLibItem, libFileUrl, retranscribeLibItem, setLibTranscript, updateLibItem, uploadLibFile, usePoll,
} from './api'
import type { LibItem, LibList } from './api'

const ACCEPT = '.mp4,.webm,.mov,.m4v,.pdf,.txt,.md,.docx,.xlsx,.pptx,.png,.jpg,.jpeg'
const IDIOMA: Record<string, string> = { es: 'espanhol', pt: 'português', en: 'inglês', zh: 'chinês' }

const tempo = (s: number) => {
  const t = Math.floor(s)
  return t >= 3600 ? `${Math.floor(t / 3600)}:${String(Math.floor(t % 3600 / 60)).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`
    : `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`
}
const tamanho = (b: number) => b >= 1024 ** 3 ? `${(b / 1024 ** 3).toFixed(1).replace('.', ',')} GB`
  : b >= 1024 ** 2 ? `${Math.round(b / 1024 ** 2)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`

/** #biblioteca?f=chy&i=<id>&t=72 → item e segundo para abrir (links da Senhora Chen). */
function lerHash(): { f?: string; i?: string; t?: number } {
  const q = window.location.hash.split('?')[1]
  if (!q) return {}
  const p = new URLSearchParams(q)
  return { f: p.get('f') ?? undefined, i: p.get('i') ?? undefined, t: p.get('t') ? Number(p.get('t')) : undefined }
}

function StatusChip({ it }: { it: LibItem }) {
  if (it.tipo === 'documento' && it.status === 'aguardando')
    return <span className="lib-chip wait"><Loader2 size={12} className="spin" aria-hidden="true" />Lendo</span>
  if (it.tipo === 'documento') return it.tem_texto ? <span className="lib-chip ok">A Senhora Chen lê</span> : <span className="lib-chip">Só download</span>
  if (it.status === 'aguardando' || it.status === 'transcrevendo')
    return <span className="lib-chip wait"><Loader2 size={12} className="spin" aria-hidden="true" />Transcrevendo</span>
  if (it.status === 'sem_transcricao') return <span className="lib-chip bad">Sem transcrição</span>
  return <span className="lib-chip ok">A Senhora Chen assistiu</span>
}

/** Manuais e vídeos do painel da máquina aberta (+ gerais). Só arquivos: nada vai para a máquina. */
/** Manuais e vídeos do painel desta máquina (e os gerais). Ver e assistir: todos. Mudar: só a equipe. */
export function BibliotecaPage({ machineId, painel, machineName }: { machineId: number; painel?: string; machineName?: string }) {
  const [filtro, setFiltro] = useState<string>(painel ?? '')
  const base = `#/m/${machineId}/biblioteca`
  const url = `/api/biblioteca?machine_id=${machineId}${filtro ? `&familia=${filtro}` : ''}`
  const [rapido, setRapido] = useState(false)
  const { data, error, reload } = usePoll<LibList>(url, rapido ? 4000 : 30000)
  const pendente = !!data?.itens.some((i) => i.status === 'aguardando' || i.status === 'transcrevendo')
  useEffect(() => setRapido(pendente), [pendente])

  const [aberto, setAberto] = useState<{ f: string; i: string; t?: number } | null>(() => {
    const h = lerHash()
    return h.f && h.i ? { f: h.f, i: h.i, t: h.t } : null
  })
  useEffect(() => {
    const onHash = () => { const h = lerHash(); if (h.f && h.i) setAberto({ f: h.f, i: h.i, t: h.t }) }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  const abrir = (it: LibItem) => { setAberto({ f: it.familia, i: it.id }); window.history.replaceState(null, '', `${base}?f=${it.familia}&i=${encodeURIComponent(it.id)}`) }
  const fechar = () => { setAberto(null); window.history.replaceState(null, '', base) }

  const [envio, setEnvio] = useState(false)
  const podeEditar = !!data?.pode_editar
  const nomePainel = (f?: string | null) => (f && data?.familias[f]) || f || ''

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h2>Manuais e vídeos</h2>
          <p>
            Material do painel {painel ? <b>{nomePainel(painel)}</b> : 'da máquina'}{machineName ? <> ({machineName})</> : null} e os gerais, que valem para todas.
            A Senhora Chen assiste aos vídeos e lê os manuais para responder, e indica o minuto certo.
          </p>
        </div>
        <span className="spacer" />
        <label className="field lib-filtro">
          Mostrar
          <select value={filtro} onChange={(e) => setFiltro(e.target.value)}>
            {painel && <option value={painel}>Painel {nomePainel(painel)} + gerais</option>}
            <option value="">Todos os painéis</option>
            {data && Object.entries(data.familias).filter(([k]) => k !== painel).map(([k, v]) => <option key={k} value={k}>{k === 'geral' ? 'Só os gerais' : `Painel ${v} + gerais`}</option>)}
          </select>
        </label>
        {podeEditar && <button className="btn primary" onClick={() => setEnvio(true)} aria-expanded={envio}><Upload size={16} aria-hidden="true" />Enviar arquivo</button>}
      </div>

      {error && !data && <div className="banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" /><p>Não consegui carregar a biblioteca. {error}</p></div>}
      {data && !data.transcreve && podeEditar && (
        <div className="banner" role="status"><AlertTriangle size={18} aria-hidden="true" />
          <p>Sem chave do Groq ou da OpenAI no <code>.env</code>, os vídeos ficam para assistir, mas a Senhora Chen não consegue transcrevê-los. Dá para enviar a legenda (.srt) à mão.</p>
        </div>
      )}

      {envio && data && podeEditar && (
        <EnvioForm familias={data.familias} padrao={filtro || painel || 'geral'} maxMb={data.max_mb}
          onClose={() => setEnvio(false)}
          onSent={(it) => { setEnvio(false); reload(); abrir(it) }} />
      )}

      {aberto && <Visualizador key={`${aberto.f}/${aberto.i}`} familia={aberto.f} id={aberto.i} inicio={aberto.t}
        familias={data?.familias ?? {}} podeEditar={podeEditar} onClose={fechar} onChanged={reload}
        onMoved={(it) => { reload(); setAberto({ f: it.familia, i: it.id }) }} />}

      <section className="panel" aria-label="Arquivos">
        {!data && !error && <p className="muted">Carregando…</p>}
        {data && data.itens.length === 0 && (
          <div className="lib-vazio">
            <p><b>Nenhum manual ou vídeo{filtro && filtro !== 'geral' ? ` do painel ${nomePainel(filtro)}` : ''} ainda.</b></p>
            {podeEditar ? <>
              <p className="muted">Envie os vídeos de treinamento e os manuais deste painel. Eles ficam aqui para assistir e baixar, e a Senhora Chen passa a usá-los nas respostas.</p>
              <button className="btn primary" onClick={() => setEnvio(true)}><Upload size={16} aria-hidden="true" />Enviar o primeiro arquivo</button>
            </> : <p className="muted">Quando a equipe Chen Hsong colocar manuais e vídeos deste painel, eles aparecem aqui.</p>}
          </div>
        )}
        {data && data.itens.length > 0 && (
          <ul className="lib-lista">
            {data.itens.map((it) => (
              <li key={`${it.familia}/${it.id}`} className={aberto?.i === it.id ? 'on' : undefined}>
                <button className="lib-item" onClick={() => abrir(it)} aria-current={aberto?.i === it.id ? 'true' : undefined}>
                  <span className={`lib-ico ${it.tipo}`} aria-hidden="true">{it.tipo === 'video' ? <PlayCircle size={20} /> : <FileText size={20} />}</span>
                  <span className="lib-txt">
                    <b>{it.titulo}</b>
                    <span className="muted small">
                      {it.familia_nome} · {it.tipo === 'video' ? `vídeo${it.duracao ? ` de ${tempo(it.duracao)}` : ''}` : it.arquivo.split('.').pop()?.toUpperCase()} · {tamanho(it.tamanho)}
                      {it.idioma && it.idioma !== 'pt' ? ` · em ${IDIOMA[it.idioma] ?? it.idioma}` : ''}
                    </span>
                  </span>
                  <StatusChip it={it} />
                </button>
                <a className="btn icon" href={libFileUrl(it, true)} title={`Baixar ${it.nome_original}`} aria-label={`Baixar ${it.titulo}`}><Download size={15} aria-hidden="true" /></a>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

function EnvioForm({ familias, padrao, maxMb, onClose, onSent }: {
  familias: Record<string, string>; padrao: string; maxMb: number; onClose: () => void; onSent: (it: LibItem) => void
}) {
  const [file, setFile] = useState<File | null>(null)
  const [titulo, setTitulo] = useState('')
  const [familia, setFamilia] = useState(padrao)
  const [prog, setProg] = useState<number | null>(null)
  const [err, setErr] = useState('')
  const grande = !!file && file.size > maxMb * 1024 * 1024

  const escolher = (f: File | null) => {
    setFile(f); setErr('')
    if (f && !titulo) setTitulo(f.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').trim())
  }
  const enviar = async (e: FormEvent) => {
    e.preventDefault()
    if (!file || grande) return
    setErr(''); setProg(0)
    try { onSent(await uploadLibFile(familia, file, titulo.trim(), setProg)) } catch (x) {
      setErr(x instanceof ApiError ? x.message : 'Não consegui enviar o arquivo.')
      setProg(null)
    }
  }
  return (
    <form className="panel lib-envio" onSubmit={enviar} aria-label="Enviar arquivo">
      <div className="panel-head"><h3>Enviar manual ou vídeo</h3>
        <button type="button" className="btn icon right" onClick={onClose} aria-label="Fechar" disabled={prog !== null}><X size={15} aria-hidden="true" /></button></div>
      <div className="lib-envio-grid">
        <label className="field">Arquivo
          <input type="file" accept={ACCEPT} onChange={(e) => escolher(e.target.files?.[0] ?? null)} disabled={prog !== null} />
          {grande ? <span className="field-error">Arquivo grande demais: o máximo é {maxMb} MB.</span>
            : <span className="field-hint">Vídeo MP4, WebM ou MOV; PDF, Word, Excel, PowerPoint, texto ou imagem.</span>}
        </label>
        <label className="field">Título
          <input value={titulo} onChange={(e) => setTitulo(e.target.value)} maxLength={120} placeholder="Ex.: Fechamento e proteção do molde" disabled={prog !== null} />
        </label>
        <label className="field">Painel
          <select value={familia} onChange={(e) => setFamilia(e.target.value)} disabled={prog !== null}>
            {Object.entries(familias).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <span className="field-hint">Geral aparece em todas as máquinas.</span>
        </label>
      </div>
      {prog !== null && (
        <div className="lib-prog" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(prog * 100)} aria-label="Envio">
          <span style={{ width: `${Math.round(prog * 100)}%` }} />
          <small>{prog < 1 ? `Enviando… ${Math.round(prog * 100)}%` : 'Salvando…'}</small>
        </div>
      )}
      {err && <p className="field-error" role="alert">{err}</p>}
      <div className="form-actions">
        <button className="btn primary" type="submit" disabled={!file || grande || prog !== null}><Upload size={15} aria-hidden="true" />Enviar para {familias[familia] ?? familia}</button>
        <button className="btn" type="button" onClick={onClose} disabled={prog !== null}>Cancelar</button>
      </div>
    </form>
  )
}

function Visualizador({ familia, id, inicio, familias, podeEditar, onClose, onChanged, onMoved }: {
  familia: string; id: string; inicio?: number; familias: Record<string, string>; podeEditar: boolean
  onClose: () => void; onChanged: () => void; onMoved: (it: LibItem) => void
}) {
  const [it, setIt] = useState<LibItem | null>(null)
  const [err, setErr] = useState('')
  const [atual, setAtual] = useState(0)
  const [original, setOriginal] = useState(false)
  const [editando, setEditando] = useState(false)
  const [confirmDel, setConfirmDel] = useState(false)
  const video = useRef<HTMLVideoElement>(null)
  const legenda = useRef<HTMLInputElement>(null)
  const ativo = useRef<HTMLLIElement>(null)
  const head = useRef<HTMLHeadingElement>(null)

  const load = useCallback(async () => {
    try { setIt(await getLibItem(familia, id)); setErr('') } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
  }, [familia, id])
  useEffect(() => { void load() }, [load])
  useEffect(() => { head.current?.scrollIntoView({ block: 'nearest' }) }, [])
  // enquanto transcreve, atualiza sozinho
  const pend = it?.status === 'aguardando' || it?.status === 'transcrevendo'
  useEffect(() => {
    if (!pend) return
    const t = window.setInterval(() => { void load(); onChanged() }, 4000)
    return () => window.clearInterval(t)
  }, [pend, load, onChanged])

  const pular = (s: number) => {
    const v = video.current
    if (!v) return
    v.currentTime = s
    void v.play().catch(() => { /* navegador bloqueou o play automático: fica pausado no ponto */ })
  }
  const segs = it?.transcricao ?? []
  const idx = segs.findIndex((s, i) => atual >= s.ini && (i === segs.length - 1 || atual < segs[i + 1].ini))
  useEffect(() => { ativo.current?.scrollIntoView({ block: 'nearest' }) }, [idx])
  const traduzido = segs.some((s) => s.pt)

  const fail = (e: unknown) => setErr(e instanceof ApiError ? e.message : String(e))
  const remover = async () => { try { await deleteLibItem(familia, id); onChanged(); onClose() } catch (e) { fail(e) } }

  if (!it) return <section className="panel">{err ? <p className="field-error">{err}</p> : <p className="muted">Abrindo…</p>}</section>
  const ext = it.arquivo.split('.').pop()?.toLowerCase()

  return (
    <section className="panel lib-viewer" aria-label={it.titulo}>
      <div className="panel-head">
        <h3 ref={head} tabIndex={-1}>{it.titulo}</h3>
        <span className="muted small">{it.familia_nome}</span>
        <span className="right form-actions">
          <a className="btn" href={libFileUrl(it, true)}><Download size={14} aria-hidden="true" />Baixar</a>
          {podeEditar && <button className="btn" onClick={() => setEditando((v) => !v)} aria-expanded={editando}><Pencil size={14} aria-hidden="true" />Editar</button>}
          <button className="btn icon" onClick={onClose} aria-label="Fechar"><X size={15} aria-hidden="true" /></button>
        </span>
      </div>

      {editando && <Edicao it={it} familias={familias} onDone={(novo) => {
        setEditando(false)
        if (novo.familia !== it.familia) onMoved(novo)
        else { setIt({ ...it, ...novo, transcricao: it.transcricao }); onChanged() }
      }} onError={fail} />}
      {err && <p className="field-error" role="alert">{err}</p>}

      {it.tipo === 'video' ? (
        <div className="lib-player">
          <video ref={video} src={libFileUrl(it)} controls preload="metadata" playsInline
            onLoadedMetadata={() => { if (inicio) pular(inicio) }}
            onTimeUpdate={(e) => setAtual(e.currentTarget.currentTime)} />
          <div className="lib-trans">
            <div className="lib-trans-head">
              <Captions size={15} aria-hidden="true" /><b>Transcrição</b>
              {traduzido && (
                <button className="btn small" onClick={() => setOriginal((v) => !v)} aria-pressed={original}>
                  {original ? 'Ver em português' : `Ver original (${IDIOMA[it.idioma] ?? it.idioma})`}
                </button>
              )}
            </div>
            {pend && <p className="muted small"><Loader2 size={13} className="spin" aria-hidden="true" /> {it.tipo === 'documento' ? 'A Senhora Chen está lendo o documento.' : 'A Senhora Chen está assistindo ao vídeo. Leva uns segundos por minuto de vídeo.'}</p>}
            {it.status === 'sem_transcricao' && podeEditar && (
              <div className="lib-sem">
                <p className="small">{it.erro || 'Não consegui transcrever este vídeo.'}</p>
                <div className="form-actions">
                  <button className="btn small" onClick={async () => { try { await retranscribeLibItem(familia, id); void load() } catch (e) { fail(e) } }}><RefreshCw size={13} aria-hidden="true" />Tentar de novo</button>
                  <button className="btn small" onClick={() => legenda.current?.click()}><Upload size={13} aria-hidden="true" />Enviar legenda (.srt)</button>
                  <input ref={legenda} type="file" accept=".srt,.vtt,.txt" hidden onChange={async (e) => {
                    const f = e.target.files?.[0]; e.target.value = ''
                    if (f) { try { setIt(await setLibTranscript(familia, id, f)); onChanged() } catch (x) { fail(x) } }
                  }} />
                </div>
              </div>
            )}
            {segs.length > 0 && (
              <ol className="lib-segs">
                {segs.map((s, i) => (
                  <li key={i} ref={i === idx ? ativo : undefined} className={i === idx ? 'on' : undefined}>
                    <button onClick={() => pular(s.ini)} aria-label={`Ir para ${tempo(s.ini)}`}>
                      <span className="lib-t">{tempo(s.ini)}</span>
                      <span>{original || !s.pt ? s.texto : s.pt}</span>
                    </button>
                  </li>
                ))}
              </ol>
            )}
          </div>
        </div>
      ) : ext === 'pdf' ? (
        <iframe className="lib-pdf" src={libFileUrl(it)} title={it.titulo} />
      ) : ext === 'png' || ext === 'jpg' || ext === 'jpeg' ? (
        <img className="lib-img" src={libFileUrl(it)} alt={it.titulo} />
      ) : (
        <p className="muted">Este tipo de arquivo não abre aqui. Use <b>Baixar</b> para abrir no computador.</p>
      )}

      <div className="lib-foot">
        <span className="muted small">Enviado em {new Date(it.enviado_em * 1000).toLocaleDateString('pt-BR')} · {it.nome_original}</span>
        <span className="spacer" />
        {podeEditar && (confirmDel ? (
          <span className="confirm">
            <button className="btn danger" onClick={remover}>Apagar “{it.titulo}”</button>
            <button className="btn" onClick={() => setConfirmDel(false)}>Cancelar</button>
          </span>
        ) : <button className="btn" onClick={() => setConfirmDel(true)}><Trash2 size={14} aria-hidden="true" />Apagar</button>)}
      </div>
    </section>
  )
}

function Edicao({ it, familias, onDone, onError }: { it: LibItem; familias: Record<string, string>; onDone: (it: LibItem) => void; onError: (e: unknown) => void }) {
  const [titulo, setTitulo] = useState(it.titulo)
  const [familia, setFamilia] = useState(it.familia)
  const salvar = async (e: FormEvent) => {
    e.preventDefault()
    if (!titulo.trim()) return
    try { onDone(await updateLibItem(it.familia, it.id, { titulo: titulo.trim(), familia })) } catch (x) { onError(x) }
  }
  return (
    <form className="lib-edicao" onSubmit={salvar}>
      <label className="field">Título<input value={titulo} onChange={(e) => setTitulo(e.target.value)} maxLength={120} />
        {!titulo.trim() && <span className="field-error">O título não pode ficar vazio.</span>}</label>
      <label className="field">Painel
        <select value={familia} onChange={(e) => setFamilia(e.target.value)}>
          {Object.entries(familias).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </label>
      <div className="form-actions"><button className="btn primary" type="submit" disabled={!titulo.trim()}>Salvar alterações</button></div>
    </form>
  )
}
