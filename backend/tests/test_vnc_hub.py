"""Hub VNC: varios espectadores, uma conexao com o painel, papel pelo login, um operador por vez."""
from __future__ import annotations

import asyncio
import struct
import time

import pytest

from app.vnc_des import des_encrypt_block, vnc_response
from app.vnc_hub import StreamTransport, VncHub
from tests.fake_vnc import FakePanel, pixel

VIEW, CONTROL = "olhar", "operar"
# formato que o noVNC pede: 32 bpp, little-endian, R no byte 0, G no 1, B no 2
NOVNC_PF = struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16)


def test_des_vetor_conhecido():
    key, block = bytes.fromhex("133457799BBCDFF1"), bytes.fromhex("0123456789ABCDEF")
    assert des_encrypt_block(key, block).hex().upper() == "85E813540F0AB405"
    assert vnc_response("abc", bytes(16)) != vnc_response("abd", bytes(16))


class Viewer:
    """Cliente VNC minimo (como o noVNC) para os testes. O hub nao pede senha: o papel vem do login."""

    def __init__(self, reader, writer):
        self.r, self.w = reader, writer
        self.width = self.height = 0

    @classmethod
    async def connect(cls, port: int):
        r, w = await asyncio.open_connection("127.0.0.1", port)
        v = cls(r, w)
        assert await r.readexactly(12) == b"RFB 003.008\n"
        w.write(b"RFB 003.008\n")
        n = (await r.readexactly(1))[0]
        assert list(await r.readexactly(n)) == [1]  # so "sem senha" (o login ja decidiu o papel)
        w.write(b"\x01")
        if struct.unpack(">I", await r.readexactly(4))[0] != 0:
            size = struct.unpack(">I", await r.readexactly(4))[0]
            reason = (await r.readexactly(size)).decode()
            w.close()
            return reason
        w.write(b"\x01")
        v.width, v.height = struct.unpack(">HH", await r.readexactly(4))
        await r.readexactly(16)
        await r.readexactly(struct.unpack(">I", await r.readexactly(4))[0])
        w.write(b"\x00\x00\x00\x00" + NOVNC_PF)
        return v

    async def frame(self, incremental: bool = False) -> list[tuple[int, int, int, int, bytes]]:
        self.w.write(b"\x03" + bytes([int(incremental)]) + struct.pack(">HHHH", 0, 0, self.width, self.height))
        assert (await asyncio.wait_for(self.r.readexactly(1), 5))[0] == 0
        n = struct.unpack(">H", (await self.r.readexactly(3))[1:])[0]
        rects = []
        for _ in range(n):
            x, y, w, h, enc = struct.unpack(">HHHHi", await self.r.readexactly(12))
            assert enc == 0
            rects.append((x, y, w, h, await self.r.readexactly(w * h * 4)))
        return rects

    def key(self, code: int = 0x61) -> None:
        self.w.write(b"\x04\x01\x00\x00" + struct.pack(">I", code))

    def click(self, x: int = 3, y: int = 2) -> None:
        self.w.write(b"\x05\x01" + struct.pack(">HH", x, y))

    def close(self) -> None:
        self.w.close()


class Front:
    """Entrada TCP so dos testes: cada porta entrega um papel (como o login faria na rota)."""

    def __init__(self, hub: VncHub):
        self.hub = hub
        self.servers = []
        self.port: dict[str, int] = {}

    async def open(self, role: str, label: str) -> int:
        n = len(self.servers)

        async def handle(reader, writer):
            await self.hub.serve(StreamTransport(reader, writer), f"{role}-{id(writer):x}",
                                 f"127.0.0.1#{n}", role, label)

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        self.servers.append(server)
        self.port[role] = server.sockets[0].getsockname()[1]
        return self.port[role]

    async def close(self) -> None:
        for s in self.servers:
            s.close()
        await self.hub.close()


async def _hub(panel_port: int, **kw) -> Front:
    hub = VncHub("127.0.0.1", panel_port, VIEW, CONTROL, idle_grace=0.2, min_interval=0.02, **kw)
    f = Front(hub)
    await f.open("view", "Ana (cliente)")
    await f.open("control", "Bruno (tecnico)")
    return f


async def _until(cond, timeout: float = 5) -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError("tempo esgotado esperando a condicao")
        await asyncio.sleep(0.02)


@pytest.fixture
def panel():
    p = FakePanel(VIEW, CONTROL)
    p.start()
    yield p
    p.stop()


def test_varios_espectadores_uma_conexao_so(panel):
    async def run():
        f = await _hub(panel.port)
        try:
            a = await Viewer.connect(f.port["view"])
            b = await Viewer.connect(f.port["view"])
            for v in (a, b):
                rects = await v.frame()
                x, y, w, h, data = rects[0]
                assert (w, h) == (8, 6)
                bgr = pixel(3, 2)  # o painel manda B,G,R; o noVNC pediu R,G,B
                assert data[(2 * 8 + 3) * 4:(2 * 8 + 3) * 4 + 3] == bytes([bgr[2], bgr[1], bgr[0]])
            assert panel.max_active == 1 and len(panel.connections) == 1 and panel.refused_busy == 0
            assert panel.roles() == ["view"]  # sem operador, o hub fica com a senha de visualizacao
            # o hub pediu ao painel so formatos basicos e 32 bpp
            assert panel.connections[0]["encodings"] == [1, 0, -223]
            a.close(); b.close()
        finally:
            await f.close()
    asyncio.run(run())


def test_handshake_sem_senha_vnc_para_o_navegador(panel):
    """O navegador nao digita senha VNC: o hub oferece so o tipo 1 (sem senha) e entra direto."""
    async def run():
        f = await _hub(panel.port)
        try:
            v = await Viewer.connect(f.port["view"])
            assert not isinstance(v, str) and (v.width, v.height) == (8, 6)
            s = next(iter(f.hub.sessions.values()))
            assert s.role == "view" and s.label == "Ana (cliente)"
            v.close()
        finally:
            await f.close()
    asyncio.run(run())


def test_espectador_nunca_mexe_no_painel(panel):
    async def run():
        f = await _hub(panel.port)
        hub = f.hub
        try:
            v = await Viewer.connect(f.port["view"])
            await v.frame()
            for _ in range(5):
                v.key(); v.click()
            await asyncio.sleep(0.3)
            assert panel.applied() == [] and all(not c["ignored"] for c in panel.connections)
            assert hub.controller is None and hub.mode == "view"
            ok, msg = await hub.take(next(iter(hub.sessions)))
            assert not ok and msg == "Cliente só visualiza a tela."
            v.close()
        finally:
            await f.close()
    asyncio.run(run())


def test_operador_so_mexe_depois_de_assumir(panel):
    """Entrar como tecnico nao basta: toques antes de assumir o controle sao descartados."""
    async def run():
        f = await _hub(panel.port)
        hub = f.hub
        try:
            op = await Viewer.connect(f.port["control"])
            await op.frame()
            op.key(0x41)
            op.click()
            await asyncio.sleep(0.3)
            assert hub.controller is None and hub.mode == "view" and panel.applied() == []
            op.close()
        finally:
            await f.close()
    asyncio.run(run())


def test_operador_assume_opera_e_devolve(panel):
    async def run():
        f = await _hub(panel.port)
        hub = f.hub
        try:
            espectador = await Viewer.connect(f.port["view"])
            await espectador.frame()
            op = await Viewer.connect(f.port["control"])
            await op.frame()
            op_sid = next(sid for sid, s in hub.sessions.items() if s.role == "control")
            assert (await hub.take(op_sid))[0]
            await _until(lambda: hub.mode == "control" and hub.ready)
            assert panel.roles()[-1] == "control" and panel.max_active == 1
            op.key(0x42)
            op.click(5, 4)
            espectador.key(0x43)  # quem so assiste continua sem mexer
            await _until(lambda: len(panel.applied()) == 2)
            await asyncio.sleep(0.2)
            assert panel.applied() == [b"\x04\x01\x00\x00" + struct.pack(">I", 0x42), b"\x05\x01" + struct.pack(">HH", 5, 4)]
            assert all(not c["ignored"] for c in panel.connections)
            # o espectador continua recebendo imagem depois da troca de senha
            assert await espectador.frame()
            assert await hub.release(op_sid)
            await _until(lambda: hub.mode == "view" and hub.ready and panel.roles()[-1] == "view")
            op.key(0x44)
            await asyncio.sleep(0.2)
            assert len(panel.applied()) == 2  # depois de devolver, nada mais passa (ate assumir de novo)
            textos = [e["text"] for e in hub.events]
            assert any("Bruno (tecnico) assumiu o controle" in t for t in textos)
            assert any("Bruno (tecnico) deixou o controle" in t for t in textos)
            espectador.close(); op.close()
        finally:
            await f.close()
    asyncio.run(run())


def test_um_operador_por_vez_e_tempo_limite(panel):
    async def run():
        f = await _hub(panel.port, control_timeout=0.6)
        hub = f.hub
        try:
            a = await Viewer.connect(f.port["control"])
            b = await Viewer.connect(f.port["control"])
            await a.frame(); await b.frame()
            sid_a, sid_b = list(hub.sessions)
            assert (await hub.take(sid_a))[0]
            ok, msg = await hub.take(sid_b)
            assert not ok and "outro operador" in msg
            st = hub.status(sid_b)
            assert st["role"] == "control" and st["controller"]["me"] is False
            assert st["controller"]["label"] == "Bruno (tecnico)"
            assert hub.status(sid_a)["controller"]["me"] is True
            await _until(lambda: hub.controller is None, timeout=4)  # 0,6 s sem uso: volta sozinho
            assert any("sem uso" in e["text"] for e in hub.events)
            await _until(lambda: hub.mode == "view" and hub.ready)
            a.close(); b.close()
        finally:
            await f.close()
    asyncio.run(run())


def test_painel_liberado_quando_ninguem_assiste(panel):
    async def run():
        f = await _hub(panel.port)
        try:
            v = await Viewer.connect(f.port["view"])
            await v.frame()
            v.close()
            await _until(lambda: panel.active == 0 and f.hub.state == "idle", timeout=4)
        finally:
            await f.close()
    asyncio.run(run())


def test_registro_identifica_a_maquina_e_vai_para_o_sink(panel):
    """O que o hub faz sozinho (tempo esgotado, operador caiu) vai para o registro, com a maquina."""
    async def run():
        linhas: list[str] = []
        hub = VncHub("127.0.0.1", panel.port, VIEW, CONTROL, name="Injetora 7", control_timeout=0.3,
                     audit_sink=linhas.append, idle_grace=0.2, min_interval=0.02)
        f = Front(hub)
        await f.open("control", "Bruno (tecnico)")
        try:
            v = await Viewer.connect(f.port["control"])
            await v.frame()
            assert (await hub.take(next(iter(hub.sessions))))[0]
            await _until(lambda: any("sem uso" in l for l in linhas), timeout=4)
            v.close()
            await _until(lambda: panel.active == 0 and hub.state == "idle", timeout=4)
        finally:
            await f.close()
        assert linhas and all(f"[Injetora 7 127.0.0.1:{panel.port}] " in l for l in linhas)
        assert not any(VIEW in l or CONTROL in l for l in linhas)
    asyncio.run(run())


def test_quieto_nao_vai_para_o_sink(panel):
    """Assumir e devolver pela rota: a rota registra com o usuario; o hub nao repete no registro."""
    async def run():
        linhas: list[str] = []
        hub = VncHub("127.0.0.1", panel.port, VIEW, CONTROL, audit_sink=linhas.append,
                     idle_grace=0.2, min_interval=0.02)
        f = Front(hub)
        await f.open("control", "Bruno (tecnico)")
        try:
            v = await Viewer.connect(f.port["control"])
            await v.frame()
            sid = next(iter(hub.sessions))
            assert (await hub.take(sid, quiet=True))[0]
            assert await hub.release(sid, "liberado pelo operador", quiet=True)
            assert linhas == []
            assert any("assumiu o controle" in e["text"] for e in hub.events)  # o status ainda mostra
            v.close()
        finally:
            await f.close()
    asyncio.run(run())


def test_fechar_hub_manda_o_motivo():
    async def run():
        class T:
            reason = "nada"

            async def close(self, reason=None):
                self.reason = reason

        from app.vnc_hub import Session
        hub = VncHub("127.0.0.1", 1, VIEW)
        t = T()
        hub.sessions["x"] = Session(hub, t, "x", "teste", "view", "Ana")
        await hub.close("máquina trocada")
        assert t.reason == "máquina trocada"
    asyncio.run(run())


def test_porta_do_painel_segue_o_provedor():
    """Beckhoff: a porta do x11vnc vem da ponte e pode ainda não existir (ou mudar)."""
    async def run():
        panel = FakePanel(VIEW, CONTROL)
        real = panel.start()
        port = {"v": None}
        hub = VncHub("127.0.0.1", 0, VIEW, CONTROL, idle_grace=0.2, min_interval=0.02,
                     port_provider=lambda: port["v"])
        hub.retry_delay = 0.05
        f = Front(hub)
        await f.open("view", "Ana")
        try:
            entra = asyncio.create_task(Viewer.connect(f.port["view"]))
            await asyncio.sleep(0.3)
            assert hub.state == "error" and "ainda não está pronta" in hub.error
            port["v"] = real
            v = await asyncio.wait_for(entra, 5)
            assert hub.port == real
            assert await v.frame()
            v.close()
        finally:
            await f.close()
            await asyncio.sleep(0.1)  # o painel falso vê a conexão fechar antes de parar
            panel.stop()

    asyncio.run(run())


def test_registro_com_rotulo_da_maquina():
    """Beckhoff: o hub liga no x11vnc local, mas o registro mostra o IP do painel."""
    linhas: list[str] = []
    hub = VncHub("127.0.0.1", 45901, VIEW, CONTROL, name="Bk", audit_sink=linhas.append,
                 audit_label="10.0.0.7")
    hub.audit("alguem entrou")
    assert linhas == ["[Bk 10.0.0.7] alguem entrou"]


# ---- rotas: tela ao vivo pelo login, autorização do cliente e controle com senha -----------

def rfb(ws) -> None:
    """Handshake do navegador no /ws/machines/{id}/vnc: sem senha VNC."""
    assert ws.receive_bytes() == b"RFB 003.008\n"
    ws.send_bytes(b"RFB 003.008\n")
    assert ws.receive_bytes() == b"\x01\x01"
    ws.send_bytes(b"\x01")
    assert ws.receive_bytes() == b"\x00\x00\x00\x00"
    ws.send_bytes(b"\x01")
    assert ws.receive_bytes()[:4] == struct.pack(">HH", 8, 6)


@pytest.fixture
def tela(tmp_path, monkeypatch, panel, accounts):
    """Frota de teste com o painel falso: `tela(client_id=None) -> id da máquina`."""
    from types import SimpleNamespace

    from app import main
    from app.machines import Machine, MachineStore
    from app.manager import Fleet
    from app.sources import SimulatedSource

    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="")
    store = MachineStore(str(tmp_path / "m.db"))
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)

    def make(client_id=None, view_only=False):
        return store.add(Machine(
            None, "Painel", "em63", "127.0.0.1", client_id=client_id, vnc_enabled=True,
            vnc_port=panel.port, vnc_view_password=VIEW,
            vnc_control_password="" if view_only else CONTROL)).id

    make.fleet = fleet
    return make


def _take(client, mid, sid, password=None, code=None):
    from tests.conftest import SENHA_TESTE
    body = {"sid": sid, "action": "take", "password": SENHA_TESTE if password is None else password}
    if code is not None:
        body["code"] = code
    return client.post(f"/api/machines/{mid}/vnc/control", json=body)


def _status(client, mid, sid):
    return client.get(f"/api/machines/{mid}/vnc/status", params={"sid": sid}).json()


def test_cliente_entra_so_visualizando_e_nao_assume(tela, client_as, accounts):
    cid = accounts.add_client("ABC").id
    mid = tela(client_id=cid)
    cliente = client_as("cliente", client_id=cid)
    assert cliente.post(f"/api/machines/{mid}/support", json={}).status_code == 200
    with cliente.websocket_connect(f"/ws/machines/{mid}/vnc?sid=c1", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _status(cliente, mid, "c1")["role"] == "view"
        r = _take(cliente, mid, "c1")
        assert r.status_code == 403 and r.json()["detail"] == "Cliente só visualiza a tela."


def test_tecnico_sem_autorizacao_nao_assume(tela, client_as, accounts):
    mid = tela(client_id=accounts.add_client("ABC").id)
    tec = client_as("tecnico")
    with tec.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _status(tec, mid, "t1")["role"] == "control"
        r = _take(tec, mid, "t1")
        assert r.status_code == 403 and r.json()["detail"] == "Precisa da autorização do cliente."


def test_tecnico_com_autorizacao_e_senha_assume(tela, client_as, accounts):
    cid = accounts.add_client("ABC").id
    mid = tela(client_id=cid)
    cliente = client_as("cliente", client_id=cid)
    tec = client_as("tecnico")
    assert cliente.post(f"/api/machines/{mid}/support", json={}).status_code == 200
    with tec.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1", subprotocols=["binary"]) as ws:
        rfb(ws)
        r = _take(tec, mid, "t1", password="senha-errada")
        # 403, não 401: senha errada aqui não é "sessão encerrada" (o navegador não desloga)
        assert r.status_code == 403 and r.json()["detail"] == "Senha ou código incorretos."
        assert tec.get("/api/me").status_code == 200
        r = _take(tec, mid, "t1")
        assert r.status_code == 200 and r.json()["ok"]
        st = _status(tec, mid, "t1")
        assert st["controller"]["me"] is True
        # o cliente vê que um técnico está atendendo, sem IP de quem opera
        vc = _status(cliente, mid, "")
        assert vc["controller"]["label"] == "Técnico em atendimento" and "peer" not in vc["controller"]
        r = tec.post(f"/api/machines/{mid}/vnc/control", json={"sid": "t1", "action": "release"})
        assert r.json()["ok"]
    acoes = [a["action"] for a in accounts.audit(machine_id=mid)]
    for acao in ("suporte_autorizado", "tela_abriu", "controle_assumido", "controle_liberado", "tela_saiu"):
        assert acao in acoes
    quem = {a["action"]: a["user_name"] for a in accounts.audit(machine_id=mid)}
    assert quem["controle_assumido"].startswith("Tecnico")
    assert all("senha" not in (a["detail"] or "").lower() for a in accounts.audit(machine_id=mid))


def test_cada_tomada_pede_senha_de_novo(tela, client_as):
    mid = tela()  # em preparação: sem cliente, não precisa de autorização
    tec = client_as("tecnico")
    with tec.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _take(tec, mid, "t1").status_code == 200
        tec.post(f"/api/machines/{mid}/vnc/control", json={"sid": "t1", "action": "release"})
        r = tec.post(f"/api/machines/{mid}/vnc/control", json={"sid": "t1", "action": "take"})
        assert r.status_code == 403


def test_sessao_de_tela_de_outra_pessoa_nao_serve(tela, client_as):
    """O sid é só um nome: assumir o controle pela sessão de outro técnico não funciona."""
    mid = tela()
    a, b = client_as("tecnico"), client_as("tecnico")
    with a.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1", subprotocols=["binary"]) as ws:
        rfb(ws)
        r = _take(b, mid, "t1")
        assert r.status_code == 409 and "Recarregue" in r.json()["detail"]
        assert _status(b, mid, "t1")["role"] is None


def test_autorizacao_expirada_tira_o_controle_em_ate_5s(tela, client_as, accounts):
    cid = accounts.add_client("ABC").id
    mid = tela(client_id=cid)
    tela.fleet.tick_interval = 0.05
    cliente = client_as("cliente", client_id=cid)
    tec = client_as("tecnico")
    # autorização de 30 min dada há 29 min e 58 s: vence em 2 s
    accounts.grant_support(mid, accounts.get_by_username("cliente1"), now=time.time() - 30 * 60 + 2)
    with tec.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _take(tec, mid, "t1").status_code == 200
        start = time.monotonic()
        while _status(tec, mid, "t1")["controller"] is not None:
            assert time.monotonic() - start < 8, "o controle não voltou para visualização"
            time.sleep(0.1)
        assert time.monotonic() - start < 2 + 5 + 1
    textos = [a["detail"] for a in accounts.audit(machine_id=mid)]
    assert any("autorização do cliente encerrada" in (t or "") for t in textos)
    assert cliente.get(f"/api/machines/{mid}/info").json()["support"]["active"] is False


def test_cliente_encerra_e_o_controle_volta_na_hora(tela, client_as, accounts):
    cid = accounts.add_client("ABC").id
    mid = tela(client_id=cid)
    cliente = client_as("cliente", client_id=cid)
    tec = client_as("tecnico")
    cliente.post(f"/api/machines/{mid}/support", json={})
    with tec.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _take(tec, mid, "t1").status_code == 200
        assert cliente.delete(f"/api/machines/{mid}/support").status_code == 200
        assert _status(tec, mid, "t1")["controller"] is None
    assert "suporte_encerrado" in [a["action"] for a in accounts.audit(machine_id=mid)]


def test_quem_pode_autorizar(tela, client_as, accounts):
    cid = accounts.add_client("ABC").id
    mid = tela(client_id=cid)
    tec, mae = client_as("tecnico"), client_as("mae")
    r = tec.post(f"/api/machines/{mid}/support", json={})
    assert r.status_code == 403
    assert tec.delete(f"/api/machines/{mid}/support").status_code == 403
    # a conta mãe só autoriza "em nome do cliente", com motivo
    assert mae.post(f"/api/machines/{mid}/support", json={}).status_code == 403
    outro = client_as("cliente")  # cliente de outro cliente: a máquina nem existe para ele
    assert outro.post(f"/api/machines/{mid}/support", json={}).status_code == 404
    em_prep = tela()
    dono = client_as("cliente", client_id=cid)
    assert dono.post(f"/api/machines/{em_prep}/support", json={}).status_code == 404


def test_mae_em_nome_do_cliente_exige_motivo_e_aparece_para_o_cliente(tela, client_as, accounts):
    cid = accounts.add_client("ABC").id
    mid = tela(client_id=cid)
    mae = client_as("mae")
    cliente = client_as("cliente", client_id=cid)
    r = mae.post(f"/api/machines/{mid}/support", json={"on_behalf": True, "reason": "  "})
    assert r.status_code == 422
    r = mae.post(f"/api/machines/{mid}/support",
                 json={"on_behalf": True, "reason": "Painel travado, cliente sem acesso"})
    assert r.status_code == 200
    sup = cliente.get(f"/api/machines/{mid}/info").json()["support"]
    assert sup["active"] and sup["on_behalf"] and sup["reason"] == "Painel travado, cliente sem acesso"
    assert sup["expires"] > time.time() + 29 * 60
    reg = [a for a in accounts.audit(machine_id=mid) if a["action"] == "suporte_autorizado_em_nome"]
    assert reg and reg[0]["highlight"] and "Painel travado" in reg[0]["detail"]
    # o técnico também vê a autorização e pode assumir
    tec = client_as("tecnico")
    assert tec.get(f"/api/machines/{mid}/info").json()["support"]["by_name"].startswith("Mae")
    # a conta mãe (com 2º fator) confirma com senha e código
    from app.security import totp_code
    u = accounts.get_by_username("mae1")
    with mae.websocket_connect(f"/ws/machines/{mid}/vnc?sid=m1", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _take(mae, mid, "m1").status_code == 403  # faltou o código
        code = totp_code(accounts.totp_secret(u.id), time.time() + 30)  # o do login já foi usado
        assert _take(mae, mid, "m1", code=code).status_code == 200


def test_maquina_em_preparacao_dispensa_autorizacao(tela, client_as):
    mid = tela()
    tec = client_as("tecnico")
    assert tec.get(f"/api/machines/{mid}/info").json()["support"]["active"] is False
    with tec.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _take(tec, mid, "t1").status_code == 200


def test_tela_de_maquina_de_outro_cliente_404(tela, client_as, accounts):
    from starlette.websockets import WebSocketDisconnect
    mid = tela(client_id=accounts.add_client("ABC").id)
    outro = client_as("cliente")
    assert outro.get(f"/api/machines/{mid}/vnc/status").status_code == 404
    assert outro.post(f"/api/machines/{mid}/vnc/control",
                      json={"sid": "x", "action": "release"}).status_code == 404
    with pytest.raises(WebSocketDisconnect) as exc:
        with outro.websocket_connect(f"/ws/machines/{mid}/vnc?sid=x", subprotocols=["binary"]) as ws:
            ws.receive_bytes()
    assert exc.value.code == 4404


def test_ver_como_cliente_entra_so_visualizando(tela, client_as):
    mid = tela()
    tec = client_as("tecnico")
    with tec.websocket_connect(f"/ws/machines/{mid}/vnc?sid=t1&as=cliente", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert _status(tec, mid, "t1")["role"] == "view"


def test_reconfigurar_maquina_avisa_o_navegador(tela, client_as):
    from starlette.websockets import WebSocketDisconnect
    a = tela()
    client = client_as("mae")
    with client.websocket_connect(f"/ws/machines/{a}/vnc?sid=olho", subprotocols=["binary"]) as ws:
        rfb(ws)
        assert client.put(f"/api/machines/{a}", json={"opcua_port": 4999}).status_code == 200
        with pytest.raises(WebSocketDisconnect) as exc:
            for _ in range(20):
                ws.receive_bytes()
        assert exc.value.reason == "máquina reconfigurada"


def test_usuario_desativado_perde_a_tela_ao_vivo(tela, monkeypatch, client_as, accounts):
    from starlette.websockets import WebSocketDisconnect

    from app import auth

    monkeypatch.setattr(auth, "SWEEP_SECONDS", 0.1)
    mid = tela()
    client = client_as("tecnico")
    uid = client.get("/api/me").json()["id"]
    with client.websocket_connect(f"/ws/machines/{mid}/vnc?sid=olho", subprotocols=["binary"]) as ws:
        rfb(ws)
        accounts.update_user(uid, active=False)
        start = time.monotonic()
        with pytest.raises(WebSocketDisconnect) as exc:
            for _ in range(10000):
                ws.receive_bytes()
        assert exc.value.code == 4401
        assert time.monotonic() - start < 5


def test_rotas_antigas_da_tela_sairam(tela, client_as):
    mid = tela()
    mae = client_as("mae")
    assert mae.get("/api/vnc/status", params={"machine": mid}).status_code == 404
    assert mae.post(f"/api/vnc/control?machine={mid}", json={"sid": "x", "action": "take"}).status_code in (404, 405)


def test_status_conta_o_que_o_painel_mandou(panel):
    """Diagnóstico: tamanho, formato nativo de cor, versão e quanto de imagem chegou do painel."""
    async def run():
        f = await _hub(panel.port)
        try:
            v = await Viewer.connect(f.port["view"])
            await v.frame()
            await _until(lambda: f.hub.panel_info.get("updates", 0) >= 1)
            info = f.hub.status()["panel"]["info"]
            assert (info["width"], info["height"]) == (8, 6)
            assert info["version"] == "3.3"
            assert info["native"] == {"bpp": 16, "depth": 16, "big_endian": False, "true_colour": True}
            assert info["updates"] >= 1 and info["bytes"] >= 8 * 6 * 4
            assert info["first_image_seconds"] is not None
            v.close()
        finally:
            await f.close()
    asyncio.run(run())
