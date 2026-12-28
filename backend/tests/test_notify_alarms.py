"""Alarmes por e-mail (passo 2 das notificações): quem recebe, junção de 2 minutos, repetição e
as telas que não podem mostrar alarme antigo de máquina sem comunicação."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from app import mailer
from app.collector import Collector
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.notify_alarms import COOLDOWN, MAX_TRIES, WINDOW, AlarmNotifier
from app.sources import SimulatedSource
from app.storage import Storage

SENHA = "senha-de-teste-123"
A1, A2 = "WarnMachineError", "WarnCycleTooLong"


class Painel:
    """Coletor de mentira: só o que o aviso pergunta."""

    def __init__(self):
        self.online, self.current_alarms = True, set()


@pytest.fixture
def env(tmp_path, monkeypatch, accounts):
    monkeypatch.setattr(mailer, "configured", lambda: True)
    store = MachineStore(str(tmp_path / "m.db"))
    abc, xyz = accounts.add_client("ABC").id, accounts.add_client("XYZ").id
    a1 = store.add(Machine(None, "SPEED 208", "chy", "10.0.0.1", client_id=abc)).id
    a2 = store.add(Machine(None, "SPARK 90", "chy", "10.0.0.2", client_id=abc)).id
    x1 = store.add(Machine(None, "JM 500", "chy", "10.0.0.3", client_id=xyz)).id
    demo = store.add(Machine(None, "Demo 1", "demo", "127.0.0.1", client_id=abc)).id
    paineis = {i: Painel() for i in (a1, a2, x1, demo)}
    fleet = SimpleNamespace(store=store, runtime=lambda i: SimpleNamespace(collector=paineis[i]))
    e = SimpleNamespace(acc=accounts, store=store, abc=abc, xyz=xyz, a1=a1, a2=a2, x1=x1, demo=demo,
                        paineis=paineis, sent=[], now=1_800_000_000.0, erro=None)

    def send(msg):
        if e.erro:
            raise e.erro
        e.sent.append(msg)

    e.n = AlarmNotifier(fleet, accounts, send, clock=lambda: e.now)

    def user(nome, role="cliente", client=abc, email=None, **prefs):
        u = accounts.add_user(nome, nome.title(), role, SENHA, client_id=client if role == "cliente" else None)
        accounts.set_notify(u.id, f"{nome}@x.com" if email is None else email, prefs)
        return u

    def passa(segundos):
        e.now += segundos
        asyncio.run(e.n.flush_due())

    e.user, e.passa = user, passa
    yield e
    store.close()


def corpo(msg):
    return msg.get_body(("plain",)).get_content()


def para(e):
    return sorted(m["To"] for m in e.sent)


# ---- quem recebe -----------------------------------------------------------------
def test_email_tem_maquina_alarme_e_hora_e_nada_da_conexao(env):
    env.user("ana")
    env.n.on_alarms(env.a1, {A1}, env.now)
    hora = time.strftime("%d/%m %H:%M", time.localtime(env.now))
    env.passa(WINDOW + 1)
    m, = env.sent
    from app.tags import alarm_label
    assert "SPEED 208" in m["Subject"] and "[DEMO]" not in m["Subject"]
    assert "SPEED 208" in corpo(m) and alarm_label(A1) in corpo(m) and hora in corpo(m)
    assert "10.0.0.1" not in m.as_string()


def test_so_quem_ativou_com_email_e_da_propria_maquina(env):
    env.user("ana")
    env.user("desligado", alarms=False)
    env.user("sememail", email="")
    env.user("outro", client=env.xyz)
    env.user("tec", role="tecnico")
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    assert para(env) == ["ana@x.com", "tec@x.com"]


def test_so_as_maquinas_escolhidas_e_nunca_a_de_outro_cliente(env):
    env.user("ana", machines=[env.a2, env.x1])  # x1 é de outro cliente: escolher não dá acesso
    for i in (env.a1, env.a2, env.x1):
        env.n.on_alarms(i, {A1}, env.now)
    env.passa(WINDOW + 1)
    m, = env.sent
    assert "SPARK 90" in corpo(m) and "SPEED 208" not in corpo(m) and "JM 500" not in corpo(m)


@pytest.mark.parametrize("muda", [
    lambda e, u: e.acc.update_user(u.id, active=False),
    lambda e, u: e.acc.update_client(e.abc, active=False),
    lambda e, u: e.acc.set_notify(u.id, "ana@x.com", {"alarms": False}),
    lambda e, u: e.store.update(e.a1, {"client_id": e.xyz}),
])
def test_perdeu_o_acesso_dentro_dos_2_minutos_nao_recebe(env, muda):
    u = env.user("ana")
    env.n.on_alarms(env.a1, {A1}, env.now)
    muda(env, u)
    env.passa(WINDOW + 1)
    assert env.sent == []


def test_sem_smtp_nao_guarda_nada(env, monkeypatch):
    env.user("ana")
    monkeypatch.setattr(mailer, "configured", lambda: False)
    env.n.on_alarms(env.a1, {A1}, env.now)
    monkeypatch.setattr(mailer, "configured", lambda: True)
    env.passa(WINDOW + 1)
    assert env.sent == []


# ---- junta e não repete ----------------------------------------------------------
def test_junta_os_alarmes_de_2_minutos(env):
    env.user("ana")
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW - 10)
    assert env.sent == []
    env.n.on_alarms(env.a2, {A2}, env.now)
    env.passa(11)
    m, = env.sent
    assert m["Subject"] == "CH Pulse: 2 alarmes em 2 máquinas"
    assert "SPEED 208" in corpo(m) and "SPARK 90" in corpo(m)
    env.passa(WINDOW * 3)
    assert len(env.sent) == 1


def test_liga_e_desliga_manda_um_por_hora_e_conta(env):
    env.user("ana")
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    for _ in range(5):
        env.passa(300)
        env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    assert len(env.sent) == 1
    env.passa(COOLDOWN)
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    assert len(env.sent) == 2 and "voltou 5 vezes" in corpo(env.sent[1])


def test_repeticao_e_por_alarme_e_por_maquina(env):
    env.user("ana")
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    env.n.on_alarms(env.a1, {A2}, env.now)
    env.n.on_alarms(env.a2, {A1}, env.now)
    env.passa(WINDOW + 1)
    assert len(env.sent) == 2


def test_diz_se_ainda_esta_ligado(env):
    env.user("ana")
    for situacao, online, ativos in (("ainda ligado", True, {A1}), ("já desligou", True, set()),
                                     ("sem comunicação", False, set())):
        env.sent.clear()
        env.paineis[env.a1].online, env.paineis[env.a1].current_alarms = online, ativos
        env.n.on_alarms(env.a1, {A1}, env.now)
        env.passa(WINDOW + 1)
        assert situacao in corpo(env.sent[0])
        env.passa(COOLDOWN)


# ---- demo, falha e texto ---------------------------------------------------------
def test_demo_no_assunto_e_separado_das_reais(env):
    env.user("ana")
    env.n.on_alarms(env.demo, {A1}, env.now)
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    assert len(env.sent) == 2
    demo, = [m for m in env.sent if m["Subject"].startswith("[DEMO]")]
    assert "SPEED 208" not in corpo(demo)


def test_falha_tenta_de_novo_sem_perder_o_alarme(env):
    env.user("ana")
    env.erro = mailer.MailError("fora do ar")
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    env.n.on_alarms(env.a2, {A2}, env.now)
    env.erro = None
    env.passa(WINDOW + 1)
    m, = env.sent
    assert "SPEED 208" in corpo(m) and "SPARK 90" in corpo(m)
    assert any(a["action"] == "alarme_email" for a in env.acc.audit(limit=20))


def test_desiste_depois_de_varias_falhas_e_registra(env):
    env.user("ana")
    env.erro = RuntimeError("qualquer erro não derruba o laço")
    env.n.on_alarms(env.a1, {A1}, env.now)
    for _ in range(MAX_TRIES + 2):
        env.passa(WINDOW + 1)
    env.erro = None
    env.passa(WINDOW + 1)
    assert env.sent == []
    falhas = [a for a in env.acc.audit(limit=20) if a["action"] == "alarme_email"]
    assert len(falhas) == 1 and "falhou" in falhas[0]["detail"]


def test_nome_da_maquina_nao_quebra_cabecalho_nem_html(env):
    env.user("ana")
    env.store.update(env.a1, {"name": "<b>X</b>\nBcc: z@w.com"})
    env.n.on_alarms(env.a1, {A1}, env.now)
    env.passa(WINDOW + 1)
    m, = env.sent
    assert m["Bcc"] is None and "\n" not in m["Subject"]
    assert "<b>X</b>" not in m.get_body(("html",)).get_content()


def test_ao_desligar_o_servidor_manda_o_que_estava_esperando(env):
    env.user("ana")
    env.n.on_alarms(env.a1, {A1}, env.now)
    asyncio.run(env.n.stop())
    assert len(env.sent) == 1


# ---- ligação com o coletor -------------------------------------------------------
def coletor(storage, avisos=None):
    return Collector(SimulatedSource(seed=1), storage,
                     on_alarms=None if avisos is None else (lambda tags, ts: avisos.append(set(tags))))


def test_coletor_avisa_so_o_alarme_novo(tmp_path):
    st, avisos = Storage(str(tmp_path / "a.db")), []
    c = coletor(st, avisos)
    c._apply(1.0, {A1: 1, A2: 0})
    c._apply(2.0, {A1: 1, A2: 0})
    c._apply(3.0, {A1: 1, A2: 1})
    assert avisos == [{A1}, {A2}]
    c2 = coletor(st, avisos)  # servidor reiniciou com os dois ainda ligados: não avisa de novo
    c2._apply(4.0, {A1: 1, A2: 1})
    assert len(avisos) == 2
    st.close()


def test_aviso_com_erro_nao_derruba_a_leitura(tmp_path):
    st = Storage(str(tmp_path / "a.db"))
    c = Collector(SimulatedSource(seed=1), st, on_alarms=lambda *_: 1 / 0)
    c._apply(1.0, {A1: 1})
    assert c.active_alarms == {A1} and c.reads == 1
    st.close()


def test_frota_leva_o_alarme_com_o_id_da_maquina(tmp_path):
    cfg = SimpleNamespace(machines_dir=str(tmp_path / "ms"), poll_seconds=1, full_poll_seconds=60, retention_days=7)
    store = MachineStore(str(tmp_path / "m.db"))
    mid = store.add(Machine(None, "M", "chy", "10.0.0.1")).id
    fleet, avisos = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=1)), []
    c = fleet._new_collector(store.get(mid), 1)
    c._apply(1.0, {A2: 1})  # sem ninguém ligado: não quebra
    fleet.on_alarms = lambda i, tags, ts: avisos.append((i, set(tags)))
    c._apply(2.0, {A1: 1})
    assert avisos == [(mid, {A1})]
    c.storage.close()
    store.close()


# ---- máquina sem comunicação não mostra alarme antigo ----------------------------
def test_status_sem_comunicacao_nao_tem_alarme_ativo(tmp_path):
    st = Storage(str(tmp_path / "a.db"))
    c = coletor(st)
    c._apply(time.time(), {A1: 1})
    assert c.status()["active_alarms"] == [A1]
    c.connected = False
    assert c.status()["active_alarms"] == [] and c.current_alarms == set()
    c.connected, c.last_ok = True, time.time() - 3600  # conectado, mas a leitura travou
    assert c.status()["active_alarms"] == []
    assert c.active_alarms == {A1}  # a memória fica: ao voltar, não vira alarme novo
    st.close()


@pytest.fixture
def offline(tmp_path, monkeypatch, accounts):
    """Uma máquina com alarme aberto há 1 h e a última leitura há 50 min."""
    from app import main
    cfg = SimpleNamespace(machines_dir=str(tmp_path / "ms"), poll_seconds=1, full_poll_seconds=60, retention_days=7,
                          vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    mid = store.add(Machine(None, "M", "chy", "10.0.0.1")).id

    class Morta(SimulatedSource):
        async def connect(self):
            raise OSError("sem rede")

    now = time.time()
    (tmp_path / "ms").mkdir()
    st = Storage(str(tmp_path / "ms" / f"{mid}.db"))
    st.open_alarm(A1, now - 3600)
    st.add_samples(now - 3000, {"CycleMonitor": 10.0})
    st.close()
    fleet = Fleet(store, cfg, source_factory=lambda m: Morta(seed=1))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(mid=mid, now=now, fleet=fleet, store=store)


def test_telas_da_maquina_sem_comunicacao(offline, client_as):
    c = client_as("tecnico")
    d = c.get(f"/api/machines/{offline.mid}/alarms").json()
    assert d["active"] == [] and d["online"] is False
    e, = d["events"]
    assert e["ended"] is None and e["last_seen"] == pytest.approx(offline.now - 3000, abs=1)
    m, = c.get("/api/machines").json()["machines"]
    assert m["status"]["active_alarms"] == 0
    f, = c.get("/api/factory").json()["alarms"]
    assert f["ended"] is None and f["last_seen"] == pytest.approx(offline.now - 3000, abs=1)


def test_relatorio_nao_diz_ativo_sem_comunicacao(offline, client_as):
    from app import reports
    client_as("tecnico")
    st = offline.fleet.storage_of(offline.mid)
    t = reports.build("alarmes", st, offline.store, offline.store.get(offline.mid),
                      offline.now - 7200, offline.now, None)
    linha, = t.rows
    assert linha[1] == "sem comunicação" and linha[2] == pytest.approx(10, abs=0.2)
