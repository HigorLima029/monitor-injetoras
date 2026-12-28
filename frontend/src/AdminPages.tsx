import { AlertTriangle, Check, Copy, ExternalLink, KeyRound, Palette, Pencil, Plus, RotateCcw, SlidersHorizontal, Trash2, Upload, X } from 'lucide-react'
import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react'
import {
  ApiError, changeMyPassword, createApiKey, listApiKeys, revokeApiKey, deleteClientLogo, resetPassword, saveBrand, saveClient, saveUser, uploadClientLogo, usePoll,
  type ApiKeyRow, type ApiKeysList, type AuditRow, type ClientRow, type MachineList, type ModuleDef, type UserRow,
} from './api'
import { ROLE_LABEL, type Me, type Role } from './auth'
import { NotifyPanel } from './NotifyPanel'
import { dateTime } from './format'
import { DEFAULT_MENU, DEFAULT_PRIMARY, MENU_CLARO, brandWarnings, logoUrl, menuTooLight, onColor, shrinkLogo } from './brand'

/* Páginas da conta mãe (Clientes, Usuários, Registros) e "Minha conta" (todos). */

const messages = (e: unknown) => (e instanceof ApiError ? e.messages : [e instanceof Error ? e.message : String(e)])

function Errors({ list }: { list: string[] }) {
  if (!list.length) return null
  return (
    <div className="banner error" role="alert">
      <AlertTriangle size={18} aria-hidden="true" />
      <div>{list.map((m) => <p key={m}>{m}</p>)}</div>
    </div>
  )
}

function Done({ text }: { text: string }) {
  if (!text) return null
  return <div className="banner info" role="status"><Check size={18} aria-hidden="true" /><p>{text}</p></div>
}

function PageHead({ title, sub, action }: { title: string; sub: string; action?: ReactNode }) {
  return (
    <div className="page-head">
      <div><h2>{title}</h2><p>{sub}</p></div>
      <span className="spacer" />
      {action}
    </div>
  )
}

/* ---- Clientes -------------------------------------------------------------------- */
export function ClientsPage() {
  const { data, error, reload } = usePoll<ClientRow[]>('/api/clients', 30000)
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  const [editName, setEditName] = useState('')
  const [errors, setErrors] = useState<string[]>([])
  const [done, setDone] = useState('')
  const [confirmOff, setConfirmOff] = useState<number | null>(null)
  const moduleDefs = usePoll<ModuleDef[]>('/api/modules', 600000).data ?? []
  const [modsFor, setModsFor] = useState<number | null>(null)
  const [modsDraft, setModsDraft] = useState<string[]>([])
  const [brandFor, setBrandFor] = useState<number | null>(null)

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErrors([]); setDone('')
    try { await fn(); setDone(ok); reload(); return true } catch (e) { setErrors(messages(e)); return false }
  }
  const create = async (ev: FormEvent) => {
    ev.preventDefault()
    if (!name.trim()) { setErrors(['Informe o nome do cliente.']); return }
    if (await run(() => saveClient({ name: name.trim() }), `Cliente ${name.trim()} criado.`)) { setName(''); setCreating(false) }
  }
  const rename = async (c: ClientRow) => {
    if (!editName.trim() || editName.trim() === c.name) { setEditing(null); return }
    if (await run(() => saveClient({ name: editName.trim() }, c.id), `Cliente renomeado para ${editName.trim()}.`)) setEditing(null)
  }

  const editingMods = data?.find((c) => c.id === modsFor) ?? null
  const toggleMod = (key: string) =>
    setModsDraft((d) => (d.includes(key) ? d.filter((k) => k !== key) : [...d, key]))
  const saveMods = async () => {
    if (!editingMods) return
    const nomes = moduleDefs.filter((m) => modsDraft.includes(m.key)).map((m) => m.label)
    const ok = await run(() => saveClient({ modules: modsDraft }, editingMods.id),
      `Módulos de ${editingMods.name} salvos: ${nomes.length ? nomes.join(', ') : 'só a base'}.`)
    if (ok) setModsFor(null)
  }

  return (
    <div className="stack">
      <PageHead title="Clientes" sub="Empresas atendidas. Cada usuário cliente vê só as máquinas do cliente dele."
        action={!creating && <button className="btn primary" onClick={() => { setCreating(true); setErrors([]) }}><Plus size={16} aria-hidden="true" />Novo cliente</button>} />
      <Errors list={errors} />
      <Done text={done} />
      {error && !data && <Errors list={[`Não consegui carregar os clientes. ${error}`]} />}
      {creating && (
        <form className="panel inline-form" onSubmit={create} aria-label="Novo cliente">
          <label className="field">Nome do cliente
            <input autoFocus value={name} onChange={(e) => setName(e.target.value)} maxLength={120} />
          </label>
          <div className="form-actions">
            <button type="submit" className="btn primary"><Check size={16} aria-hidden="true" />Criar cliente</button>
            <button type="button" className="btn" onClick={() => { setCreating(false); setName('') }}>Cancelar</button>
          </div>
        </form>
      )}
      <div className="panel">
        {!data && !error && <p className="muted">Carregando…</p>}
        {data && data.length === 0 && <p className="muted" style={{ margin: 0 }}>Nenhum cliente ainda. Use <b>Novo cliente</b>.</p>}
        {data && data.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Cliente</th><th className="right-num">Máquinas</th><th>Situação</th><th aria-label="Ações" /></tr></thead>
              <tbody>
                {data.map((c) => (
                  <tr key={c.id} className={c.active ? '' : 'inactive'}>
                    <td>
                      {editing === c.id ? (
                        <form className="row-edit" onSubmit={(e) => { e.preventDefault(); rename(c) }}>
                          <input aria-label={`Novo nome de ${c.name}`} autoFocus value={editName} onChange={(e) => setEditName(e.target.value)} maxLength={120} />
                          <button type="submit" className="btn">Salvar</button>
                          <button type="button" className="btn" onClick={() => setEditing(null)}>Cancelar</button>
                        </form>
                      ) : c.name}
                    </td>
                    <td className="num right-num">{c.machines}</td>
                    <td>{c.active ? 'Ativo' : 'Desativado'}</td>
                    <td className="row-actions">
                      {editing !== c.id && <button className="btn" onClick={() => { setEditing(c.id); setEditName(c.name) }}><Pencil size={14} aria-hidden="true" />Renomear</button>}
                      <button className="btn" aria-expanded={modsFor === c.id}
                        onClick={() => { setErrors([]); setDone(''); setBrandFor(null); setModsFor(modsFor === c.id ? null : c.id); setModsDraft(c.modules) }}>
                        <SlidersHorizontal size={14} aria-hidden="true" />Módulos ({c.modules.length}/{moduleDefs.length || c.modules.length})
                      </button>
                      <button className="btn" aria-expanded={brandFor === c.id}
                        onClick={() => { setErrors([]); setDone(''); setModsFor(null); setBrandFor(brandFor === c.id ? null : c.id) }}>
                        <Palette size={14} aria-hidden="true" />Aparência
                      </button>
                      {c.active ? (confirmOff === c.id ? (
                        <span className="confirm">
                          <button className="btn danger" onClick={() => { setConfirmOff(null); run(() => saveClient({ active: false }, c.id), `Cliente ${c.name} desativado: os usuários dele não entram mais.`) }}>Desativar “{c.name}”</button>
                          <button className="btn" onClick={() => setConfirmOff(null)}>Cancelar</button>
                        </span>
                      ) : (
                        <button className="btn" onClick={() => setConfirmOff(c.id)}>Desativar</button>
                      )) : (
                        <button className="btn" onClick={() => run(() => saveClient({ active: true }, c.id), `Cliente ${c.name} reativado.`)}>Reativar</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {editingMods && (
          <fieldset className="modules-box" aria-label={`Módulos de ${editingMods.name}`}>
            <legend>Módulos de {editingMods.name}</legend>
            <p className="muted small">Sempre liberado: Visão geral, Temperaturas, Produção e Alarmes. Marque o que este cliente contratou.</p>
            <div className="modules-grid">
              {moduleDefs.map((m) => (
                <label key={m.key} className="check">
                  <input type="checkbox" checked={modsDraft.includes(m.key)} onChange={() => toggleMod(m.key)} />
                  {m.label}
                </label>
              ))}
            </div>
            <div className="form-actions">
              <button className="btn primary" onClick={saveMods}><Check size={16} aria-hidden="true" />Salvar módulos</button>
              <button className="btn" onClick={() => setModsDraft(moduleDefs.map((m) => m.key))}>Marcar todos</button>
              <button className="btn" onClick={() => setModsDraft([])}>Só a base</button>
              <button className="btn" onClick={() => setModsFor(null)}>Cancelar</button>
            </div>
          </fieldset>
        )}
        {data?.find((c) => c.id === brandFor) && (
          <BrandEditor key={brandFor} client={data.find((c) => c.id === brandFor)!}
            onClose={() => setBrandFor(null)}
            onSaved={(msg) => { setBrandFor(null); setErrors([]); setDone(msg); reload() }} />
        )}
        <p className="muted small" style={{ marginBottom: 0 }}>Desativar um cliente tira o acesso de todos os usuários dele (quem estiver logado sai em até 10 s). Reativar devolve.</p>
      </div>
    </div>
  )
}

/* ---- Aparência do cliente (logo e cores) ------------------------------------------ */
function ColorField({ label, hint, value, fallback, onChange }: {
  label: string; hint: string; value: string | null; fallback: string; onChange: (v: string | null) => void
}) {
  const [text, setText] = useState(value ?? '')
  const id = label.replace(/\W+/g, '-').toLowerCase()
  return (
    <div className="brand-color">
      <label htmlFor={`${id}-txt`}>{label}</label>
      <div className="brand-color-row">
        <input type="color" aria-label={`${label}: escolher`} value={value ?? fallback}
          onChange={(e) => { setText(e.target.value); onChange(e.target.value) }} />
        <input id={`${id}-txt`} value={text} placeholder={`${fallback} (padrão)`} maxLength={7} spellCheck={false}
          onChange={(e) => {
            const v = e.target.value.trim()
            setText(v)
            if (!v) onChange(null)
            else if (/^#?[0-9a-fA-F]{6}$/.test(v)) onChange((v.startsWith('#') ? v : `#${v}`).toLowerCase())
          }} />
        <button type="button" className="btn" disabled={value === null} onClick={() => { setText(''); onChange(null) }}>Padrão</button>
      </div>
      <span className="muted small">{hint}</span>
    </div>
  )
}

function BrandEditor({ client, onClose, onSaved }: { client: ClientRow; onClose: () => void; onSaved: (msg: string) => void }) {
  const [primary, setPrimary] = useState<string | null>(client.brand.primary)
  const [menu, setMenu] = useState<string | null>(client.brand.menu)
  const current = logoUrl({ ...client.brand, client_id: client.id })
  // logo: undefined = manter o atual; null = remover; Blob = trocar
  const [logo, setLogo] = useState<Blob | null | undefined>(undefined)
  const [logoPreview, setLogoPreview] = useState<string | null>(null)
  const [errors, setErrors] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [resetN, setResetN] = useState(0)  // recria os campos de cor ao voltar ao padrão
  useEffect(() => () => { if (logoPreview) URL.revokeObjectURL(logoPreview) }, [logoPreview])

  const shownLogo = logo === undefined ? current : logo === null ? null : logoPreview
  const p = primary ?? DEFAULT_PRIMARY
  const m = menu ?? DEFAULT_MENU
  const warnings = brandWarnings(primary)
  const blocked = menuTooLight(menu)

  const pick = async (f: File | undefined) => {
    if (!f) return
    setErrors([])
    try {
      const blob = await shrinkLogo(f)
      setLogo(blob)
      setLogoPreview(URL.createObjectURL(blob))
    } catch (e) { setErrors(messages(e)) }
  }
  const reset = () => { setPrimary(null); setMenu(null); setLogo(current ? null : undefined); setResetN((n) => n + 1) }
  const save = async () => {
    setErrors([]); setBusy(true)
    try {
      await saveBrand(client.id, primary, menu)
      if (logo instanceof Blob) await uploadClientLogo(client.id, logo)
      else if (logo === null) await deleteClientLogo(client.id)
      const padrao = !primary && !menu && (logo === null || (logo === undefined && !current))
      onSaved(padrao ? `${client.name} voltou ao padrão Chen Hsong.` : `Aparência de ${client.name} salva.`)
    } catch (e) { setErrors(messages(e)) } finally { setBusy(false) }
  }

  return (
    <fieldset className="modules-box brand-box" aria-label={`Aparência de ${client.name}`}>
      <legend>Aparência de {client.name}</legend>
      <p className="muted small">O que os usuários deste cliente veem: logo no menu e no Painel da fábrica, e as cores. Use “Ver como o cliente” numa máquina dele para conferir.</p>
      <Errors list={errors} />
      <div className="brand-grid">
        <div className="brand-fields">
          <div className="brand-color">
            <span className="label">Logo</span>
            <div className="brand-color-row">
              <label className="btn">
                <Upload size={14} aria-hidden="true" />Escolher logo
                <input type="file" accept="image/png,image/jpeg" className="sr-only"
                  onChange={(e) => { pick(e.target.files?.[0]); e.target.value = '' }} />
              </label>
              <button type="button" className="btn" disabled={!shownLogo} onClick={() => { setLogo(null) }}>
                <Trash2 size={14} aria-hidden="true" />Remover logo
              </button>
            </div>
            <span className="muted small">PNG ou JPG. A tela reduz para caber no menu. O menu é escuro: prefira a versão clara/branca do logo.</span>
          </div>
          <ColorField key={`p${resetN}`} label="Cor principal" hint="Botões, item ativo do menu e destaques." value={primary} fallback={DEFAULT_PRIMARY} onChange={setPrimary} />
          <ColorField key={`m${resetN}`} label="Cor do menu" hint="Fundo do menu lateral. Precisa ser escura (o texto do menu é claro)." value={menu} fallback={DEFAULT_MENU} onChange={setMenu} />
        </div>
        <div className="brand-preview" aria-label="Prévia">
          <div className="bp-rail" style={{ background: m }}>
            {shownLogo ? <img src={shownLogo} alt="" /> : <span className="bp-logo-text">Chen Hsong</span>}
            <span className="bp-item">Máquinas</span>
            <span className="bp-item on" style={{ boxShadow: `inset 3px 0 0 ${p}` }}>Visão geral</span>
            <span className="bp-item">Alarmes</span>
            {(primary || menu || shownLogo) && <span className="bp-powered">powered by Chen Hsong</span>}
          </div>
          <div className="bp-main">
            <span className="bp-title">Prévia</span>
            <span className="bp-btn" style={{ background: p, color: onColor(p) }}>Botão principal</span>
            <span className="bp-bar"><i style={{ background: p }} /></span>
          </div>
        </div>
      </div>
      {blocked && <Errors list={[MENU_CLARO]} />}
      {warnings.length > 0 && (
        <div className="banner warning" role="status">
          <AlertTriangle size={18} aria-hidden="true" />
          <div>{warnings.map((w) => <p key={w}>{w}</p>)}</div>
        </div>
      )}
      <div className="form-actions">
        <button className="btn primary" onClick={save} disabled={busy || blocked}><Check size={16} aria-hidden="true" />{busy ? 'Salvando…' : 'Salvar aparência'}</button>
        <button className="btn" onClick={reset}><RotateCcw size={14} aria-hidden="true" />Voltar ao padrão Chen Hsong</button>
        <button className="btn" onClick={onClose}><X size={14} aria-hidden="true" />Cancelar</button>
      </div>
    </fieldset>
  )
}

/* ---- Usuários -------------------------------------------------------------------- */
interface UserDraft { username: string; name: string; role: Exclude<Role, 'mae'>; client_id: string; password: string }
const EMPTY_USER: UserDraft = { username: '', name: '', role: 'tecnico', client_id: '', password: '' }

export function UsersPage({ me }: { me: Me }) {
  const { data, error, reload } = usePoll<UserRow[]>('/api/users', 30000)
  const clients = usePoll<ClientRow[]>('/api/clients', 60000).data ?? []
  const [roleFilter, setRoleFilter] = useState('')
  const [clientFilter, setClientFilter] = useState('')
  const [form, setForm] = useState<{ id: number | null; d: UserDraft } | null>(null)
  const [pwFor, setPwFor] = useState<UserRow | null>(null)
  const [newPw, setNewPw] = useState('')
  const [errors, setErrors] = useState<string[]>([])
  const [done, setDone] = useState('')

  const shown = useMemo(() => (data ?? []).filter((u) =>
    (!roleFilter || u.role === roleFilter) && (!clientFilter || String(u.client_id ?? '') === clientFilter)), [data, roleFilter, clientFilter])

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErrors([]); setDone('')
    try { await fn(); setDone(ok); reload(); return true } catch (e) { setErrors(messages(e)); return false }
  }
  const submit = async (ev: FormEvent) => {
    ev.preventDefault()
    if (!form) return
    const d = form.d
    const problems: string[] = []
    if (form.id === null && !d.username.trim()) problems.push('Informe o login.')
    if (!d.name.trim()) problems.push('Informe o nome.')
    if (d.role === 'cliente' && !d.client_id) problems.push('Escolha o cliente deste usuário.')
    if (form.id === null && d.password.length < 8) problems.push('A senha precisa ter pelo menos 8 caracteres.')
    if (problems.length) { setErrors(problems); return }
    const client_id = d.role === 'cliente' ? +d.client_id : null
    const ok = form.id === null
      ? await run(() => saveUser({ username: d.username.trim(), name: d.name.trim(), role: d.role, client_id, password: d.password }), `Usuário ${d.username.trim().toLowerCase()} criado.`)
      : await run(() => saveUser({ name: d.name.trim(), role: d.role, ...(client_id !== null ? { client_id } : {}) }, form.id!), 'Usuário atualizado.')
    if (ok) setForm(null)
  }
  const setD = <K extends keyof UserDraft>(k: K, v: UserDraft[K]) => setForm((f) => f && { ...f, d: { ...f.d, [k]: v } })

  return (
    <div className="stack">
      <PageHead title="Usuários" sub="Técnicos e usuários de cliente. A conta mãe só é criada pelo comando do servidor."
        action={!form && <button className="btn primary" onClick={() => { setForm({ id: null, d: EMPTY_USER }); setErrors([]); setDone('') }}><Plus size={16} aria-hidden="true" />Novo usuário</button>} />
      <Errors list={errors} />
      <Done text={done} />
      {error && !data && <Errors list={[`Não consegui carregar os usuários. ${error}`]} />}

      {form && (
        <form className="panel inline-form" onSubmit={submit} noValidate aria-label={form.id === null ? 'Novo usuário' : 'Editar usuário'}>
          <div className="panel-head">
            <h3>{form.id === null ? 'Novo usuário' : `Editar ${form.d.username}`}</h3>
            <button type="button" className="btn icon right" onClick={() => setForm(null)} aria-label="Fechar formulário"><X size={16} aria-hidden="true" /></button>
          </div>
          <div className="form-row">
            {form.id === null && (
              <label className="field">Login
                <input autoFocus autoComplete="off" value={form.d.username} onChange={(e) => setD('username', e.target.value)} maxLength={60} />
              </label>
            )}
            <label className="field">Nome
              <input value={form.d.name} onChange={(e) => setD('name', e.target.value)} maxLength={120} />
            </label>
            <label className="field">Perfil
              <select value={form.d.role} onChange={(e) => setD('role', e.target.value as UserDraft['role'])}>
                <option value="tecnico">Técnico</option>
                <option value="cliente">Cliente</option>
              </select>
            </label>
            {form.d.role === 'cliente' && (
              <label className="field">Cliente
                <select value={form.d.client_id} onChange={(e) => setD('client_id', e.target.value)}>
                  <option value="">Escolha…</option>
                  {clients.filter((c) => c.active || String(c.id) === form.d.client_id).map((c) => <option key={c.id} value={String(c.id)}>{c.name}</option>)}
                </select>
              </label>
            )}
            {form.id === null && (
              <label className="field">Senha inicial
                <input type="password" autoComplete="new-password" value={form.d.password} onChange={(e) => setD('password', e.target.value)} />
                <span className="field-hint">Pelo menos 8 caracteres. A pessoa pode trocar em Minha conta.</span>
              </label>
            )}
          </div>
          <div className="form-actions">
            <button type="submit" className="btn primary"><Check size={16} aria-hidden="true" />{form.id === null ? 'Criar usuário' : 'Salvar alterações'}</button>
            <button type="button" className="btn" onClick={() => setForm(null)}>Cancelar</button>
          </div>
        </form>
      )}

      {pwFor && (
        <form className="panel inline-form" aria-label={`Nova senha de ${pwFor.username}`} onSubmit={async (e) => {
          e.preventDefault()
          if (await run(() => resetPassword(pwFor.id, newPw), `Senha de ${pwFor.username} redefinida; as sessões dele foram encerradas.`)) { setPwFor(null); setNewPw('') }
        }}>
          <label className="field">Nova senha de {pwFor.name} ({pwFor.username})
            <input type="password" autoFocus autoComplete="new-password" value={newPw} onChange={(e) => setNewPw(e.target.value)} />
            <span className="field-hint">A pessoa sai de todos os aparelhos e entra com a senha nova.</span>
          </label>
          <div className="form-actions">
            <button type="submit" className="btn primary"><KeyRound size={16} aria-hidden="true" />Redefinir senha</button>
            <button type="button" className="btn" onClick={() => { setPwFor(null); setNewPw('') }}>Cancelar</button>
          </div>
        </form>
      )}

      <div className="filters" role="search" aria-label="Filtrar usuários">
        <label className="field">Perfil
          <select value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)}>
            <option value="">Todos</option><option value="mae">Conta mãe</option><option value="tecnico">Técnico</option><option value="cliente">Cliente</option>
          </select>
        </label>
        <label className="field">Cliente
          <select value={clientFilter} onChange={(e) => setClientFilter(e.target.value)}>
            <option value="">Todos</option>
            {clients.map((c) => <option key={c.id} value={String(c.id)}>{c.name}</option>)}
          </select>
        </label>
      </div>

      <div className="panel">
        {!data && !error && <p className="muted">Carregando…</p>}
        {data && shown.length === 0 && <p className="muted" style={{ margin: 0 }}>Nenhum usuário neste filtro.</p>}
        {shown.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Nome</th><th>Login</th><th>Perfil</th><th>Cliente</th><th>2º fator</th><th>Situação</th><th aria-label="Ações" /></tr></thead>
              <tbody>
                {shown.map((u) => (
                  <tr key={u.id} className={u.active ? '' : 'inactive'}>
                    <td>{u.name}{u.id === me.id && <span className="muted"> (você)</span>}</td>
                    <td>{u.username}</td>
                    <td>{ROLE_LABEL[u.role]}</td>
                    <td>{u.client_name || '—'}</td>
                    <td>{u.has_totp ? 'Sim' : 'Não'}</td>
                    <td>{u.active ? 'Ativo' : 'Desativado'}</td>
                    <td className="row-actions">
                      {u.role !== 'mae' && (
                        <button className="btn" onClick={() => { setForm({ id: u.id, d: { username: u.username, name: u.name, role: u.role as UserDraft['role'], client_id: u.client_id ? String(u.client_id) : '', password: '' } }); setErrors([]); setDone('') }}>
                          <Pencil size={14} aria-hidden="true" />Editar
                        </button>
                      )}
                      <button className="btn" onClick={() => { setPwFor(u); setNewPw(''); setErrors([]); setDone('') }}><KeyRound size={14} aria-hidden="true" />Redefinir senha</button>
                      {u.role !== 'mae' && (u.active
                        ? <button className="btn" onClick={() => run(() => saveUser({ active: false }, u.id), `${u.name} desativado: saiu de todos os aparelhos.`)}>Desativar</button>
                        : <button className="btn" onClick={() => run(() => saveUser({ active: true }, u.id), `${u.name} reativado.`)}>Reativar</button>)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}

/* ---- Registros ------------------------------------------------------------------- */
const ACTION_LABEL: Record<string, string> = {
  login: 'Entrou', login_falhou: 'Login recusado', logout: 'Saiu', cadastro: 'Cadastro',
  senha_trocada: 'Trocou a própria senha', senha_recusada: 'Senha atual incorreta',
  tela_abriu: 'Abriu a tela ao vivo', tela_saiu: 'Fechou a tela ao vivo', tela: 'Tela ao vivo',
  controle_assumido: 'Assumiu o controle', controle_liberado: 'Devolveu o controle', controle_recusado: 'Controle recusado',
  suporte_autorizado: 'Autorizou o suporte', suporte_autorizado_em_nome: 'Suporte autorizado em nome do cliente',
  suporte_encerrado: 'Encerrou o suporte',
  molde_trocado: 'Trocou o molde', parada_classificada: 'Informou motivo de parada', ordem: 'Ordem de produção', relatorio: 'Baixou relatório', assistente: 'Perguntou à Senhora Chen',
}

/** "2026-12-09" do campo de data -> segundos (início ou fim do dia, no horário local). */
const dayToEpoch = (day: string, end = false) => (day ? new Date(`${day}T${end ? '23:59:59' : '00:00:00'}`).getTime() / 1000 : null)

export function AuditPage() {
  const users = usePoll<UserRow[]>('/api/users', 60000).data ?? []
  const clients = usePoll<ClientRow[]>('/api/clients', 60000).data ?? []
  const machines = usePoll<MachineList>('/api/machines', 60000).data?.machines ?? []
  const [userId, setUserId] = useState('')
  const [clientId, setClientId] = useState('')
  const [machineId, setMachineId] = useState('')
  const [since, setSince] = useState('')
  const [until, setUntil] = useState('')
  const params = new URLSearchParams({ limit: '500' })
  if (userId) params.set('user_id', userId)
  if (clientId) params.set('client_id', clientId)
  if (machineId) params.set('machine_id', machineId)
  const s = dayToEpoch(since)
  const u = dayToEpoch(until, true)
  if (s !== null) params.set('since', String(s))
  if (u !== null) params.set('until', String(u))
  const { data, error } = usePoll<AuditRow[]>(`/api/audit?${params}`, 15000)
  const machineName = (id: number | null) => (id === null ? '' : machines.find((m) => m.id === id)?.name ?? `Máquina ${id}`)
  const clientName = (id: number | null) => (id === null ? '' : clients.find((c) => c.id === id)?.name ?? '')

  return (
    <div className="stack">
      <PageHead title="Registros" sub="Quem fez o quê e quando: entradas, cadastro, autorizações de suporte e controle da tela. Os mais recentes primeiro." />
      <div className="filters" role="search" aria-label="Filtrar registros">
        <label className="field">Pessoa
          <select value={userId} onChange={(e) => setUserId(e.target.value)}>
            <option value="">Todas</option>
            {users.map((x) => <option key={x.id} value={String(x.id)}>{x.name} ({x.username})</option>)}
          </select>
        </label>
        <label className="field">Cliente
          <select value={clientId} onChange={(e) => setClientId(e.target.value)}>
            <option value="">Todos</option>
            {clients.map((c) => <option key={c.id} value={String(c.id)}>{c.name}</option>)}
          </select>
        </label>
        <label className="field">Máquina
          <select value={machineId} onChange={(e) => setMachineId(e.target.value)}>
            <option value="">Todas</option>
            {machines.map((m) => <option key={m.id} value={String(m.id)}>{m.name}</option>)}
          </select>
        </label>
        <label className="field">De<input type="date" value={since} onChange={(e) => setSince(e.target.value)} /></label>
        <label className="field">Até<input type="date" value={until} onChange={(e) => setUntil(e.target.value)} /></label>
      </div>
      {error && !data && <Errors list={[`Não consegui carregar os registros. ${error}`]} />}
      <div className="panel">
        {!data && !error && <p className="muted">Carregando…</p>}
        {data && data.length === 0 && <p className="muted" style={{ margin: 0 }}>Nenhum registro neste filtro.</p>}
        {data && data.length > 0 && (
          <div className="table-wrap">
            <table className="audit">
              <thead><tr><th>Quando</th><th>Quem</th><th>O quê</th><th>Máquina</th><th>Cliente</th><th>Detalhe</th><th>IP</th></tr></thead>
              <tbody>
                {data.map((r, i) => (
                  <tr key={`${r.time}-${i}`} className={r.highlight ? 'highlight' : ''}>
                    <td className="num nowrap">{dateTime(r.time)}</td>
                    <td>{r.user_name ?? <span className="muted">sistema</span>}{r.role && <span className="muted"> · {ROLE_LABEL[r.role as Role] ?? r.role}</span>}</td>
                    <td>{r.highlight && <AlertTriangle size={14} aria-label="Destacado" />} {ACTION_LABEL[r.action] ?? r.action}</td>
                    <td>{machineName(r.machine_id)}</td>
                    <td>{clientName(r.client_id)}</td>
                    <td className="detail">{r.detail}</td>
                    <td className="num">{r.ip}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.length === 500 && <p className="muted small">Mostrando os 500 mais recentes. Use os filtros para ver mais antigos.</p>}
      </div>
    </div>
  )
}

/* ---- Minha conta ----------------------------------------------------------------- */
export function MyAccountPage({ me }: { me: Me }) {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [again, setAgain] = useState('')
  const [errors, setErrors] = useState<string[]>([])
  const [done, setDone] = useState('')
  const [busy, setBusy] = useState(false)
  const minimo = me.role === 'mae' ? 12 : 8

  const submit = async (ev: FormEvent) => {
    ev.preventDefault()
    setDone('')
    const problems: string[] = []
    if (!current) problems.push('Informe a senha atual.')
    if (next.length < minimo) problems.push(`A senha nova precisa ter pelo menos ${minimo} caracteres.`)
    if (next !== again) problems.push('A confirmação não é igual à senha nova.')
    setErrors(problems)
    if (problems.length) return
    setBusy(true)
    try {
      await changeMyPassword(current, next)
      setCurrent(''); setNext(''); setAgain('')
      setDone('Senha trocada. Este aparelho continua conectado; os outros saíram.')
    } catch (e) {
      setErrors(messages(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="stack narrow">
      <PageHead title="Minha conta" sub={`${me.name} · ${ROLE_LABEL[me.role]}${me.client_name ? ` · ${me.client_name}` : ''} · login ${me.username}`} />
      <Errors list={errors} />
      <Done text={done} />
      <form className="panel inline-form" onSubmit={submit} noValidate aria-label="Trocar a senha">
        <h3 style={{ margin: 0 }}>Trocar a senha</h3>
        <label className="field">Senha atual
          <input type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
        </label>
        <label className="field">Senha nova
          <input type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
          <span className="field-hint">Pelo menos {minimo} caracteres.</span>
        </label>
        <label className="field">Repita a senha nova
          <input type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} />
        </label>
        <div className="form-actions">
          <button type="submit" className="btn primary" disabled={busy}><KeyRound size={16} aria-hidden="true" />{busy ? 'Trocando…' : 'Trocar a senha'}</button>
        </div>
      </form>
      <NotifyPanel />
      {me.role === 'mae' && <p className="muted small">O 2º fator da conta mãe é trocado pelo comando do servidor (<code>resetar-2fa</code>).</p>}
    </div>
  )
}


// ---- API pública: chaves (só conta mãe) -------------------------------------------
const VALIDADE: Record<string, string> = { '30': '30 dias', '90': '90 dias', '365': '1 ano', null: 'Sem prazo' }

function keyStatus(k: ApiKeyRow): { label: string; cls: string } {
  if (k.revoked_at) return { label: 'Revogada', cls: 'muted' }
  if (k.expires && k.expires * 1000 < Date.now()) return { label: 'Vencida', cls: 'muted' }
  return { label: 'Ativa', cls: '' }
}

export function ApiKeysPage() {
  const keys = usePoll<ApiKeysList>('/api/api-keys', 30000)
  const clients = usePoll<ClientRow[]>('/api/clients', 60000)
  const machines = usePoll<MachineList>('/api/machines', 60000)
  const [list, setList] = useState<ApiKeysList | null>(null)
  const [name, setName] = useState('')
  const [clientId, setClientId] = useState<number | ''>('')
  const [allMachines, setAllMachines] = useState(true)
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [mods, setMods] = useState<Set<string>>(new Set())
  const [expires, setExpires] = useState<string>('365')
  const [errors, setErrors] = useState<string[]>([])
  const [created, setCreated] = useState<{ key: string; name: string; client: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const [busy, setBusy] = useState(false)

  const data = list ?? keys.data
  const client = clients.data?.find((c) => c.id === clientId)
  const clientMachines = (machines.data?.machines ?? []).filter((m) => m.client_id === clientId)
  const clientApiModules = (data?.modules ?? []).filter((m) => client?.modules.includes(m))

  const reload = async () => setList(await listApiKeys())
  const pickClient = (id: number | '') => { setClientId(id); setPicked(new Set()); setMods(new Set()); setAllMachines(true) }
  const toggle = <T,>(set: Set<T>, v: T) => { const s = new Set(set); if (s.has(v)) s.delete(v); else s.add(v); return s }

  const submit = async (ev: FormEvent) => {
    ev.preventDefault()
    const problems: string[] = []
    if (!name.trim()) problems.push('Dê um nome para a chave (ex.: "ERP do cliente").')
    if (clientId === '') problems.push('Escolha o cliente.')
    if (!allMachines && picked.size === 0) problems.push('Escolha ao menos uma máquina, ou "todas as do cliente".')
    setErrors(problems)
    if (problems.length || clientId === '') return
    setBusy(true)
    try {
      const r = await createApiKey({ name: name.trim(), client_id: clientId, machines: allMachines ? 'all' : [...picked],
        modules: [...mods], expires_days: expires === 'null' ? null : Number(expires) })
      setCreated({ key: r.key, name: r.name, client: r.client_name }); setCopied(false)
      setName(''); pickClient('')
      await reload()
    } catch (e) { setErrors(messages(e)) } finally { setBusy(false) }
  }

  const revoke = async (k: ApiKeyRow) => {
    if (!window.confirm(`Revogar a chave "${k.name}" de ${k.client_name}? O sistema que usa essa chave para de funcionar na hora, e não dá para desfazer.`)) return
    try { await revokeApiKey(k.id); await reload() } catch (e) { setErrors(messages(e)) }
  }

  const copy = async () => {
    if (!created) return
    try { await navigator.clipboard.writeText(created.key); setCopied(true) } catch { setCopied(false) }
  }

  return (
    <div className="stack">
      <PageHead title="API" sub="Chaves para sistemas de clientes lerem os dados do CH Pulse. Só leitura; cada chave vê só as máquinas do cliente dela."
        action={<a className="btn" href="/api/v1/docs" target="_blank" rel="noreferrer"><ExternalLink size={14} aria-hidden="true" />Documentação da API</a>} />
      <Errors list={errors} />
      {created && (
        <div className="banner info" role="status">
          <KeyRound size={18} aria-hidden="true" />
          <div className="api-key-once">
            <p><b>Chave "{created.name}" gerada para {created.client}.</b> Copie agora: ela não aparece de novo. Entregue ao cliente por um canal seguro (não por e-mail aberto nem grupo).</p>
            <code className="api-key-code">{created.key}</code>
            <div className="form-actions">
              <button type="button" className="btn" onClick={copy}><Copy size={14} aria-hidden="true" />{copied ? 'Copiada' : 'Copiar'}</button>
              <button type="button" className="btn" onClick={() => setCreated(null)}>Já copiei, esconder</button>
            </div>
          </div>
        </div>
      )}

      <form className="panel inline-form" onSubmit={submit} noValidate aria-label="Gerar chave de API">
        <h3 style={{ margin: 0 }}>Gerar chave de API</h3>
        <label className="field">Nome da chave
          <input value={name} maxLength={80} onChange={(e) => setName(e.target.value)} placeholder='Ex.: "ERP da Plásticos ABC"' />
        </label>
        <label className="field">Cliente
          <select value={clientId} onChange={(e) => pickClient(e.target.value ? Number(e.target.value) : '')}>
            <option value="">Escolha o cliente…</option>
            {(clients.data ?? []).filter((c) => c.active).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        {client && (
          <>
            <fieldset className="field">
              <legend>Máquinas</legend>
              <div className="notify-row">
                <label className="check"><input type="radio" name="apimaq" checked={allMachines} onChange={() => setAllMachines(true)} /> Todas as do cliente ({clientMachines.length})</label>
                <label className="check"><input type="radio" name="apimaq" checked={!allMachines} onChange={() => setAllMachines(false)} /> Só estas:</label>
              </div>
              {!allMachines && (
                <div className="check-grid">
                  {clientMachines.map((m) => (
                    <label key={m.id} className="check"><input type="checkbox" checked={picked.has(m.id)} onChange={() => setPicked(toggle(picked, m.id))} /> {m.name}</label>
                  ))}
                </div>
              )}
              <span className="field-hint">Máquina que entrar no cliente depois só aparece em chaves com "todas".</span>
            </fieldset>
            <fieldset className="field">
              <legend>O que a chave pode ler</legend>
              <span className="field-hint">Sempre: lista de máquinas, dados ao vivo, produção e alarmes. Além disso, só módulos que o cliente tem:</span>
              {clientApiModules.length === 0 ? <span className="muted small">O cliente não tem Paradas, OEE nem Ordens liberados.</span> : (
                <div className="notify-row">
                  {clientApiModules.map((m) => (
                    <label key={m} className="check"><input type="checkbox" checked={mods.has(m)} onChange={() => setMods(toggle(mods, m))} /> {data?.module_labels[m] ?? m}</label>
                  ))}
                </div>
              )}
            </fieldset>
            <label className="field">Validade
              <select value={expires} onChange={(e) => setExpires(e.target.value)}>
                {(data?.expires_choices ?? [30, 90, 365, null]).map((d) => <option key={String(d)} value={String(d)}>{VALIDADE[String(d)]}</option>)}
              </select>
            </label>
          </>
        )}
        <div className="form-actions">
          <button type="submit" className="btn primary" disabled={busy}><KeyRound size={16} aria-hidden="true" />{busy ? 'Gerando…' : 'Gerar chave'}</button>
        </div>
      </form>

      <section className="panel">
        <h3 style={{ marginTop: 0 }}>Chaves</h3>
        {!data ? <p className="muted small">Carregando…</p> : data.keys.length === 0 ? <p className="muted small">Nenhuma chave gerada ainda.</p> : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>Nome</th><th>Cliente</th><th>Chave</th><th>Máquinas</th><th>Módulos</th><th>Validade</th><th>Último uso</th><th>Situação</th><th /></tr></thead>
              <tbody>
                {data.keys.map((k) => {
                  const st = keyStatus(k)
                  return (
                    <tr key={k.id} className={st.cls}>
                      <td>{k.name}<div className="muted small">por {k.created_by} em {dateTime(k.created)}</div></td>
                      <td>{k.client_name}</td>
                      <td><code>{k.prefix}…</code></td>
                      <td>{k.machines === 'all' ? 'Todas' : `${k.machines.length} escolhida(s)`}</td>
                      <td>{k.module_labels.length ? k.module_labels.join(', ') : 'Só o básico'}</td>
                      <td>{k.expires ? new Date(k.expires * 1000).toLocaleDateString('pt-BR') : 'Sem prazo'}</td>
                      <td>{k.last_used ? dateTime(k.last_used) : 'Nunca'}</td>
                      <td>{st.label}</td>
                      <td>{st.label === 'Ativa' && <button type="button" className="btn" onClick={() => revoke(k)} aria-label={`Revogar a chave ${k.name}`}><Trash2 size={14} aria-hidden="true" />Revogar</button>}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
