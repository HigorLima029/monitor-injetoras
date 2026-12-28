import {
  AlertTriangle, ArrowLeft, Building2, ClipboardList, Eye, EyeOff, Factory, LayoutDashboard, ListTree, LogOut,
  KeySquare, Monitor, MonitorPlay, Moon, Package, Server, Sun, SunMoon, Thermometer, UserCog, Users, Boxes, ClipboardCheck, PauseCircle, SlidersHorizontal, FileDown, Sparkles, BookOpen, Wrench, BarChart3, Tv } from 'lucide-react'
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import type { Info } from './api'
import { machineUrl, usePoll, useLive } from './api'
import { isStaff, ROLE_LABEL, useMe, type Me } from './auth'
import { ApiKeysPage, AuditPage, ClientsPage, MyAccountPage, UsersPage } from './AdminPages'
import { LoginPage } from './LoginPage'
import { MachinesPage } from './MachinesPage'
import { StateBadge } from './components/widgets'
import { EstoPanel } from './hmi/EstoPanel'
import { HmiPanel } from './hmi/HmiPanel'
import { TelaAoVivo } from './TelaAoVivo'
import { ago } from './format'
import { AlarmsPage, Overview, ProductionPage, Temperatures, Variables, type PageProps } from './pages'
import { useTheme, type ThemeChoice } from './theme'
import { MoldsPage } from './MoldsPage'
import { StopsPage } from './StopsPage'
import { OrdersPage } from './OrdersPage'
import { ParamsPage } from './ParamsPage'
import { ReportsPage } from './ReportsPage'
import { SenhoraChenPage } from './SenhoraChenPage'
import { BibliotecaPage } from './BibliotecaPage'
import { AuvoPage } from './AuvoPage'
import { ChenHome } from './ChenHome'
import { ComparePage } from './ComparePage'
import { FactoryPanel } from './FactoryPanel'
import { ModulesContext, PAGE_MODULE, ROUTE_MODULE } from './modules'
import { BrandContext, isCustom, logoUrl, useApplyBrand, type Brand } from './brand'
import { MachineSwitcher } from './MachineSwitcher'
import { machineHref, parseRoute, type AdminPageId, type MachinePageId, type Route } from './routes'

const MACHINE_PAGES: { id: MachinePageId; label: string; icon: ReactNode; render: (p: PageProps & { asClient: boolean; me: Me }) => ReactNode }[] = [
  { id: 'geral', label: 'Visão geral', icon: <LayoutDashboard size={18} />, render: (p) => <Overview {...p} /> },
  { id: 'chen', label: 'Senhora Chen', icon: <Sparkles size={18} />, render: (p) => <SenhoraChenPage key={`${p.info.machine_id}-${p.me.id}`} machineId={p.info.machine_id} machineName={p.info.machine_name} userId={p.me.id} /> },
  { id: 'biblioteca', label: 'Manuais e vídeos', icon: <BookOpen size={18} />, render: (p) => <BibliotecaPage key={`${p.info.machine_id}-${p.info.painel ?? ''}`} machineId={p.info.machine_id} painel={p.info.painel} machineName={p.info.machine_name} /> },
  { id: 'painel', label: 'Painel da máquina', icon: <Monitor size={18} />, render: (p) => p.info.profile === 'inovance'
    ? <EstoPanel status={p.live?.status ?? null} api={p.api} />
    : <HmiPanel status={p.live?.status ?? null} api={p.api} /> },
  { id: 'tela', label: 'Tela ao vivo', icon: <MonitorPlay size={18} />, render: (p) => <TelaAoVivo key={`${p.info.machine_id}-${p.asClient}`} me={p.me} machineId={p.info.machine_id} machineName={p.info.machine_name} kind={p.info.kind} asClient={p.asClient} /> },
  { id: 'temperaturas', label: 'Temperaturas', icon: <Thermometer size={18} />, render: (p) => <Temperatures {...p} /> },
  { id: 'producao', label: 'Produção', icon: <Package size={18} />, render: (p) => <ProductionPage {...p} /> },
  { id: 'paradas', label: 'Paradas', icon: <PauseCircle size={18} />, render: (p) => <StopsPage key={p.info.machine_id} machineId={p.info.machine_id} api={p.api} canEditReasons={isStaff(p.me) && !p.asClient} /> },
  { id: 'parametros', label: 'Parâmetros', icon: <SlidersHorizontal size={18} />, render: (p) => <ParamsPage key={p.info.machine_id} machineId={p.info.machine_id} api={p.api} /> },
  { id: 'relatorios', label: 'Relatórios', icon: <FileDown size={18} />, render: (p) => <ReportsPage key={p.info.machine_id} machineId={p.info.machine_id} machineName={p.info.machine_name} api={p.api} tokens={p.tokens} /> },
  { id: 'alarmes', label: 'Alarmes', icon: <AlertTriangle size={18} />, render: (p) => <AlarmsPage {...p} /> },
  { id: 'variaveis', label: 'Variáveis', icon: <ListTree size={18} />, render: (p) => <Variables {...p} /> },
]
const ADMIN_PAGES: { id: AdminPageId; label: string; icon: ReactNode }[] = [
  { id: 'clientes', label: 'Clientes', icon: <Building2 size={18} /> },
  { id: 'usuarios', label: 'Usuários', icon: <Users size={18} /> },
  { id: 'registros', label: 'Registros', icon: <ClipboardList size={18} /> },
  { id: 'api', label: 'API', icon: <KeySquare size={18} /> },
]

const THEME_NEXT: Record<ThemeChoice, ThemeChoice> = { auto: 'light', light: 'dark', dark: 'auto' }
const THEME_TEXT: Record<ThemeChoice, string> = { auto: 'Tema: do sistema', light: 'Tema: claro', dark: 'Tema: escuro' }

export default function App() {
  const { me, loading, offline, setMe, logout } = useMe()
  const [wasLogged, setWasLogged] = useState(false)
  useEffect(() => { if (me) setWasLogged(true) }, [me])

  if (loading) return <main className="login-page"><p className="muted">Carregando…</p></main>
  if (!me) {
    return (
      <>
        {offline && (
          <div className="banner error" role="alert" style={{ margin: 16 }}>
            <AlertTriangle size={18} aria-hidden="true" />
            <p>O servidor do Monitor não respondeu. Confira se ele está rodando e recarregue a página.</p>
          </div>
        )}
        <LoginPage onLogged={setMe} expired={wasLogged} />
      </>
    )
  }
  return <Shell me={me} onLogout={logout} />
}

function Shell({ me, onLogout }: { me: Me; onLogout: () => void }) {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash))
  const { choice, setChoice, tokens } = useTheme()
  const [now, setNow] = useState(() => Date.now() / 1000)
  const staff = isStaff(me)
  const [logoOk, setLogoOk] = useState(true)
  // "Ver como o cliente" vale para a máquina aberta nesta aba (conta mãe e técnico)
  const [asClient, setAsClient] = useState(false)
  const machineId = route.kind === 'm' ? route.id : null
  useEffect(() => { setAsClient(false) }, [machineId])
  const viewAsClient = staff && asClient

  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    const onHash = () => setRoute(parseRoute(window.location.hash))
    window.addEventListener('hashchange', onHash)
    return () => { window.clearInterval(id); window.removeEventListener('hashchange', onHash) }
  }, [])

  // página de administração só para a conta mãe: os outros voltam para Máquinas
  useEffect(() => {
    const todos = ['m', 'maquinas', 'conta', 'moldes', 'ordens', 'comparar', 'fabrica']
    const modulo = ROUTE_MODULE[route.kind]
    const liberado = !modulo || me.modules.includes(modulo)  // módulo do cliente (equipe tem todos)
    const permitido = (todos.includes(route.kind) && liberado) || me.role === 'mae' || (route.kind === 'auvo' && staff)
    if (!permitido) window.location.hash = '#/maquinas'
  }, [route, me.role, me.modules, staff])
  const temRota = (k: string) => me.modules.includes(k)

  const infoUrl = machineId === null ? null : machineUrl(machineId, '/info', viewAsClient)
  const info = usePoll<Info>(infoUrl, 30000)
  const { live, linked, gone } = useLive(machineId, viewAsClient)
  const notFound = machineId !== null && (gone || info.status === 404)
  // só o dado desta máquina E desta visão (equipe ou "como o cliente"): nada da anterior aparece
  const current = info.data && info.dataUrl === infoUrl ? info.data : null

  // A réplica da tela é da IHM CHY; num painel B&R/Beckhoff ela não se aplica.
  // módulos da visão: cliente = os dele; equipe no "ver como o cliente" = os do cliente da máquina
  const mods: string[] | null = me.role === 'cliente' ? me.modules
    : viewAsClient ? (current?.client_modules ?? []) : null
  const pages = MACHINE_PAGES.filter((p) =>
    (p.id !== 'painel' || current?.kind === 'chy' || current?.kind === 'demo' || current?.kind === 'inovance') &&
    (p.id !== 'tela' || current?.vnc === true) &&
    (mods === null || !PAGE_MODULE[p.id] || mods.includes(PAGE_MODULE[p.id])))
  const page = route.kind === 'm' ? (pages.find((p) => p.id === route.page) ?? pages[0]) : null
  // uma página que não existe para este tipo de máquina vira a Visão geral
  useEffect(() => {
    if (route.kind === 'm' && current && page && page.id !== route.page) window.location.replace(machineHref(route.id, page.id))
  }, [route, current, page])

  // aparência: o cliente vê a dele; a equipe vê a do cliente no "ver como o cliente"
  const brand: Brand | null = me.role === 'cliente' ? (me.brand ?? null) : viewAsClient ? (current?.client_brand ?? null) : null
  useApplyBrand(brand, choice)
  const clientLogo = logoUrl(brand)
  const brandName = me.role === 'cliente' ? me.client_name : (current?.client ?? '')

  const status = live?.status
  const activeCount = status?.active_alarms.length ?? 0
  // estável entre renders: os painéis refazem a busca só quando a máquina ou a visão mudam
  const api = useCallback((path: string) => machineUrl(machineId ?? 0, path, viewAsClient), [machineId, viewAsClient])

  return (
    <div className="shell">
      <nav className="rail" aria-label="Seções">
        <div className={`brand${logoOk || clientLogo ? ' com-logo' : ''}`}>
          {clientLogo
            ? <img className="brand-logo" src={clientLogo} alt={brandName || 'Logo do cliente'} />
            : logoOk
            ? <img className="brand-logo" src="/logo-chenhsong.png" alt="Chen Hsong" onError={() => setLogoOk(false)} />
            : <Factory size={26} className="brand-mark" aria-hidden="true" />}
          <div><strong>CH Pulse</strong><span>{me.role === 'cliente' ? me.client_name : 'Chen Hsong'}</span></div>
        </div>
        <div className="nav">
          <a href="#/maquinas" aria-current={route.kind === 'maquinas' ? 'page' : undefined}>
            <Server size={18} />Máquinas
          </a>
          {temRota('moldes') && (
            <a href="#/moldes" aria-current={route.kind === 'moldes' ? 'page' : undefined}>
              <Boxes size={18} />Moldes
            </a>
          )}
          {temRota('ordens') && (
            <a href="#/ordens" aria-current={route.kind === 'ordens' ? 'page' : undefined}>
              <ClipboardCheck size={18} />Ordens
            </a>
          )}
          {temRota('fabrica') && (
            <a href="#/fabrica" aria-current={route.kind === 'fabrica' ? 'page' : undefined}>
              <Tv size={18} />Painel da fábrica
            </a>
          )}
          {temRota('comparar') && (
            <a href="#/comparar" aria-current={route.kind === 'comparar' ? 'page' : undefined}>
              <BarChart3 size={18} />Comparar
            </a>
          )}
          {temRota('chen') && (
            <a href="#/chen" aria-current={route.kind === 'chen' ? 'page' : undefined}>
              <Sparkles size={18} />Senhora Chen
            </a>
          )}
          {staff && (
            <a href="#/auvo" aria-current={route.kind === 'auvo' ? 'page' : undefined}>
              <Wrench size={18} />Auvo
            </a>
          )}
          {route.kind === 'm' && current && (
            <>
              <span className="nav-group">{current.machine_name}</span>
              {pages.map((p) => (
                <a key={p.id} href={machineHref(route.id, p.id)} aria-current={page?.id === p.id ? 'page' : undefined}>
                  {p.icon}{p.label}
                  {p.id === 'alarmes' && activeCount > 0 && <span className="count" aria-label={`${activeCount} ativos`}>{activeCount}</span>}
                </a>
              ))}
            </>
          )}
          {me.role === 'mae' && (
            <>
              <span className="nav-group">Administração</span>
              {ADMIN_PAGES.map((p) => (
                <a key={p.id} href={`#/${p.id}`} aria-current={route.kind === p.id ? 'page' : undefined}>{p.icon}{p.label}</a>
              ))}
            </>
          )}
        </div>
        <div className="rail-foot">
          <div className="who">
            <strong>{me.name}</strong>
            <span>{ROLE_LABEL[me.role]}{me.role === 'cliente' && me.client_name ? ` · ${me.client_name}` : ''}</span>
          </div>
          <a className="foot-link" href="#/conta" aria-current={route.kind === 'conta' ? 'page' : undefined}><UserCog size={15} aria-hidden="true" />Minha conta</a>
          <button onClick={onLogout}><LogOut size={15} aria-hidden="true" />Sair</button>
          <button onClick={() => setChoice(THEME_NEXT[choice])} title="Trocar tema">
            {choice === 'dark' ? <Moon size={15} /> : choice === 'light' ? <Sun size={15} /> : <SunMoon size={15} />}
            {THEME_TEXT[choice]}
          </button>
          <span>Somente leitura: os dados nunca alteram a máquina.</span>
          {isCustom(brand) && <span className="powered">powered by Chen Hsong</span>}
        </div>
      </nav>

      <BrandContext.Provider value={brand}>
      <main className="main">
        {route.kind === 'maquinas' && <MachinesPage me={me} />}
        {route.kind === 'moldes' && <MoldsPage me={me} />}
        {route.kind === 'ordens' && <OrdersPage />}
        {route.kind === 'auvo' && staff && <AuvoPage />}
        {route.kind === 'comparar' && <ComparePage tokens={tokens} staff={staff} />}
        {route.kind === 'chen' && <ChenHome userId={me.id} showClient={staff} />}
        {route.kind === 'fabrica' && <FactoryPanel />}

        {route.kind === 'conta' && <MyAccountPage me={me} />}
        {me.role === 'mae' && route.kind === 'clientes' && <ClientsPage />}
        {me.role === 'mae' && route.kind === 'usuarios' && <UsersPage me={me} />}
        {me.role === 'mae' && route.kind === 'registros' && <AuditPage />}
        {me.role === 'mae' && route.kind === 'api' && <ApiKeysPage />}

        {route.kind === 'm' && notFound && (
          <div className="stack">
            <div className="banner error" role="alert">
              <AlertTriangle size={18} aria-hidden="true" />
              <p>Máquina não encontrada.</p>
            </div>
            <p><a className="btn" href="#/maquinas"><ArrowLeft size={14} aria-hidden="true" />Voltar para Máquinas</a></p>
          </div>
        )}

        {route.kind === 'm' && !notFound && (
          <>
            <header className="machine-bar">
              <h1>{current?.machine_name ?? 'Carregando…'}</h1>
              {current && status && <StateBadge state={status.state} />}
              {current?.simulate && <span className="sim-flag">Dados simulados</span>}
              {current?.client && <span className="muted">{current.client}</span>}
              <MachineSwitcher currentId={route.id} page={route.page} showClient={staff} />
              <span className="spacer" />
              {current && (
                <div className="meta">
                  <span>Última leitura <b>{ago(status?.last_ok ?? null, now)}</b></span>
                  {current.opcua_url && (
                    <span>{current.kind === 'ads' ? 'Controlador' : 'Gateway'} <b>{current.opcua_url.replace(/^(opc\.tcp|ads):\/\//, '')}</b></span>
                  )}
                  <span>Variáveis <b>{status?.tag_count ?? '—'}</b></span>
                </div>
              )}
              {staff && (
                <button className={asClient ? 'btn primary' : 'btn'} onClick={() => setAsClient((v) => !v)} aria-pressed={asClient}>
                  {asClient ? <EyeOff size={14} aria-hidden="true" /> : <Eye size={14} aria-hidden="true" />}
                  {asClient ? 'Voltar à visão da equipe' : 'Ver como o cliente'}
                </button>
              )}
            </header>

            {viewAsClient && (
              <div className="banner info" role="status">
                <Eye size={18} aria-hidden="true" />
                <p>Você está vendo esta máquina como o cliente vê: sem IP, portas e erros de conexão, e a tela ao vivo só visualizando.</p>
              </div>
            )}
            {info.error && !current && info.status !== 404 && (
              <div className="banner error" role="alert">
                <AlertTriangle size={18} aria-hidden="true" />
                <p>O servidor do Monitor não respondeu. Recarregue a página em instantes.</p>
              </div>
            )}
            {current && status && !status.connected && (
              <div className="banner" role="alert">
                <AlertTriangle size={18} aria-hidden="true" />
                <p>
                  Sem conexão com {current.kind === 'ads' ? 'o controlador' : 'a máquina'}. O Monitor tenta de novo sozinho.
                  {staff && !viewAsClient && status.last_error && <> Último erro: <span className="muted">{status.last_error.replace(/\.+$/, '')}</span>.</>}
                </p>
              </div>
            )}
            {current && !linked && <p className="muted small">Reconectando ao fluxo ao vivo…</p>}

            <ModulesContext.Provider value={mods}>
              {current && page ? page.render({ info: current, live, tokens, now, api, asClient: viewAsClient, me }) : !info.error && <p className="muted">Carregando…</p>}
            </ModulesContext.Provider>
          </>
        )}
      </main>
      </BrandContext.Provider>
    </div>
  )
}
