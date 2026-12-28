"""Manuais e vídeos por painel: envio, transcrição com tempos, tradução e busca da Senhora Chen."""
import json
import shutil
import subprocess
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import library, main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from tests.test_api_machines import _settings

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg não instalado")

SEGMENTOS_ES = [
    {"start": 0.0, "end": 6.0, "text": "Lo primero que vamos a hacer es ajustar la velocidad de cierre."},
    {"start": 6.0, "end": 40.0, "text": "Etapa 3 y la baja presión, son varias posiciones."},
    {"start": 72.0, "end": 80.0, "text": "Este es el punto de partida de la seguridad del molde."},
]
TRADUCAO = {
    1: "A primeira coisa que vamos fazer é ajustar a velocidade de fechamento.",
    2: "Etapa 3 e a baixa pressão, são várias posições.",
    3: "Este é o ponto de partida da segurança do molde.",
}


class FakeIA:
    def __init__(self):
        self.stt: list[httpx.Request] = []
        self.chat: list[dict] = []
        self.stt_fail = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/audio/transcriptions"):
            self.stt.append(req)
            if self.stt_fail:
                return httpx.Response(500, json={"error": "x"})
            return httpx.Response(200, json={"language": "spanish", "duration": 80.0, "text": "...",
                                             "segments": SEGMENTOS_ES})
        body = json.loads(req.content)
        self.chat.append(body)
        if "tools" not in body:  # tradução
            lines = body["messages"][-1]["content"].splitlines()
            return httpx.Response(200, json={"choices": [{"message": {"content": "\n".join(
                f"{i}. {TRADUCAO[i]}" for i in range(1, len(lines) + 1))}}]})
        tools = [m for m in body["messages"] if m["role"] == "tool"]
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content":
            "Isso aparece no vídeo Proteção do molde, aos 1:12. Abra em Manuais e vídeos." if tools else "Oi!"}}]})


@pytest.fixture
def api(tmp_path, monkeypatch, accounts, client_as):
    """Logado como conta mãe. A máquina CHY é do cliente ABC (ids['abc'])."""
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    chy = store.add(Machine(None, "Bancada CHY", "chy", "127.0.0.1", client_id=abc)).id
    br = store.add(Machine(None, "JM228", "em63", "127.0.0.2")).id
    settings = _settings(tmp_path)
    settings.ia_provider, settings.ia_api_key, settings.ia_model, settings.ia_base_url = "groq", "chave", "", ""
    settings.conhecimento_dir = str(tmp_path / "sem-manual")
    settings.biblioteca_dir = str(tmp_path / "biblioteca")
    settings.biblioteca_max_mb = 5
    settings.ia_limite_dia_cliente = 0
    monkeypatch.setattr(main.app.state, "fleet", Fleet(store, settings), raising=False)
    fake = FakeIA()
    monkeypatch.setattr(main.app.state, "assistant_transport", httpx.MockTransport(fake), raising=False)
    yield client_as("mae"), fake, settings, {"chy": chy, "br": br, "abc": abc}


@pytest.fixture(scope="module")
def video(tmp_path_factory) -> bytes:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg não instalado")
    out = tmp_path_factory.mktemp("v") / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=2",
                    "-f", "lavfi", "-i", "sine=f=440:d=2", "-shortest", "-c:v", "libx264", "-c:a", "aac",
                    str(out)], check=True)
    return out.read_bytes()


def _wait(client, fam, id, done=("pronto", "sem_transcricao")):
    for _ in range(100):
        item = client.get(f"/api/biblioteca/{fam}/{id}").json()
        if item["status"] in done:
            return item
        time.sleep(0.05)
    raise AssertionError(item)


def test_familia_da_maquina():
    f = library.familia_da_maquina
    assert f(Machine(None, "X", "chy", "h")) == "chy" and f(Machine(None, "X", "em63", "h")) == "br"
    assert f(Machine(None, "X", "ads", "h")) == "beckhoff" and f(Machine(None, "X", "inovance", "h")) == "inovance"
    assert f(Machine(None, "JM228 MK6 B&R", "demo", "h")) == "br"
    assert f(Machine(None, "SPARK EH 168 Inovance", "demo", "h")) == "inovance"
    assert f(Machine(None, "Bancada", "demo", "h")) == "chy"


@needs_ffmpeg
def test_envio_transcreve_traduz_e_serve(api, video):
    client, fake, settings, ids = api
    r = client.post("/api/biblioteca/chy?nome=part1.mp4&titulo=Proteção do molde", content=video)
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["tipo"] == "video" and item["familia"] == "chy" and item["tamanho"] == len(video)
    item = _wait(client, "chy", item["id"])
    assert item["status"] == "pronto" and item["idioma"] == "es" and item["duracao"]
    seg = item["transcricao"][2]
    assert seg["ini"] == 72.0 and seg["texto"].startswith("Este es") and seg["pt"].startswith("Este é o ponto")
    # o áudio foi para o whisper com tempos por frase
    sent = fake.stt[0].content
    assert b"verbose_json" in sent and b"whisper-large-v3-turbo" in sent and b"language" not in sent

    lst = client.get(f"/api/biblioteca?familia=chy&machine_id={ids['chy']}").json()
    assert lst["painel_aberto"] == "chy" and lst["transcreve"] is True
    assert [i["titulo"] for i in lst["itens"]] == ["Proteção do molde"] and "transcricao" not in lst["itens"][0]
    assert client.get("/api/biblioteca?familia=br").json()["itens"] == []

    f = client.get(f"/api/biblioteca/chy/{item['id']}/arquivo", headers={"Range": "bytes=0-99"})
    assert f.status_code == 206 and len(f.content) == 100 and f.headers["content-type"] == "video/mp4"
    d = client.get(f"/api/biblioteca/chy/{item['id']}/arquivo?download=1")
    assert d.status_code == 200 and "attachment" in d.headers["content-disposition"] and "part1.mp4" in d.headers["content-disposition"]


@needs_ffmpeg
def test_senhora_chen_cita_o_video_do_painel(api, video):
    client, fake, settings, ids = api
    item = client.post("/api/biblioteca/chy?nome=a.mp4&titulo=Proteção do molde", content=video).json()
    _wait(client, "chy", item["id"])
    fake.chat.clear()
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "como ajusto a segurança do molde?"}],
                                                 "machine_id": ids["chy"]})
    data = r.json()
    assert data["tools_used"] == ["manuais_e_videos"]
    pre = [m for m in fake.chat[0]["messages"] if m["role"] == "tool"][0]
    out = json.loads(pre["content"])
    assert out["painel"] == "CHY" and out["trechos"][0]["minuto"] == "1:12"
    assert "segurança do molde" in out["trechos"][0]["trecho"]  # busca no texto traduzido
    assert "1:12 Este é o ponto" in out["trechos"][0]["trecho"]  # cada frase com o seu minuto
    assert data["fontes"] == [{"familia": "chy", "id": item["id"], "titulo": "Proteção do molde", "tipo": "video",
                               "minuto": "1:12", "segundos": 72, "pagina": None}]
    system = fake.chat[0]["messages"][0]["content"]
    assert "painel CHY" in system and "manuais_e_videos" in system

    # máquina B&R não vê o vídeo da CHY (e sem material não faz a busca automática)
    fake.chat.clear()
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "como ajusto a segurança do molde?"}],
                                                 "machine_id": ids["br"]})
    assert r.json()["tools_used"] == [] and r.json()["fontes"] == []


@needs_ffmpeg
def test_sem_chave_fica_sem_transcricao_e_aceita_legenda(api, video):
    client, fake, settings, _ = api
    fake.stt_fail = True
    item = client.post("/api/biblioteca/chy?nome=a.mp4", content=video).json()
    assert item["titulo"] == "a"
    item = _wait(client, "chy", item["id"])
    assert item["status"] == "sem_transcricao" and "erro 500" in item["erro"]
    srt = "1\n00:00:01,000 --> 00:00:04,500\nFeche a porta de segurança\n\n2\n00:01:12,000 --> 00:01:15,000\nBaixa pressão\n"
    r = client.put(f"/api/biblioteca/chy/{item['id']}/transcricao", content=srt.encode())
    assert r.status_code == 200 and r.json()["status"] == "pronto"
    assert [s["ini"] for s in r.json()["transcricao"]] == [1.0, 72.0]
    assert client.put(f"/api/biblioteca/chy/{item['id']}/transcricao", content=b"sem tempo").status_code == 422


def test_documento_pdf_e_texto(api, tmp_path):
    client, _, _, _ = api
    r = client.post("/api/biblioteca/geral?nome=guia.txt&titulo=Guia de segurança",
                    content="Antes de ajustar o fechamento confira a porta de segurança.".encode())
    assert r.status_code == 201
    item = _wait(client, "geral", r.json()["id"])
    assert item["tem_texto"] is True
    hits = main._lib().search("porta de segurança", ["chy", "geral"])
    assert hits[0]["titulo"] == "Guia de segurança" and hits[0]["pagina"] == 1
    # geral aparece junto de qualquer painel
    assert [i["titulo"] for i in client.get("/api/biblioteca?familia=br").json()["itens"]] == ["Guia de segurança"]


def test_validacoes(api):
    client, _, settings, _ = api
    assert client.post("/api/biblioteca/xyz?nome=a.mp4", content=b"x").status_code == 404
    assert client.post("/api/biblioteca/chy?nome=a.exe", content=b"MZ").status_code == 422
    assert client.post("/api/biblioteca/chy?nome=a.mp4", content=b"nao e video nenhum").status_code == 422
    assert client.post("/api/biblioteca/chy?nome=a.pdf", content=b"").status_code == 422
    big = b"%PDF" + b"0" * (6 * 1024 * 1024)
    assert client.post("/api/biblioteca/chy?nome=a.pdf", content=big).status_code == 413
    assert list((main._lib().folder / "chy").iterdir()) == []  # nada sobrou no disco
    assert client.get("/api/biblioteca/chy/A_B..x").status_code == 404
    assert client.get("/api/biblioteca/chy/nao-existe/arquivo").status_code == 404


def test_renomear_mudar_de_painel_e_apagar(api):
    client, _, _, _ = api
    item = client.post("/api/biblioteca/chy?nome=m.pdf&titulo=Manual", content=b"%PDF-1.4 vazio").json()
    _wait(client, "chy", item["id"])
    r = client.patch(f"/api/biblioteca/chy/{item['id']}", json={"titulo": "Manual B&R", "familia": "br"})
    assert r.status_code == 200 and r.json()["familia"] == "br"
    assert client.get(f"/api/biblioteca/chy/{item['id']}").status_code == 404
    assert client.get(f"/api/biblioteca/br/{item['id']}/arquivo").status_code == 200
    assert client.delete(f"/api/biblioteca/br/{item['id']}").status_code == 204
    assert client.get("/api/biblioteca").json()["itens"] == []


def test_legendas_e_tempos():
    segs = library.parse_subtitles("WEBVTT\n\n00:05.000 --> 00:09.000\n<b>Olá</b>\n\n1:12 baixa pressão\n1:30 fim")
    assert [(s["ini"], s["texto"]) for s in segs] == [(5.0, "Olá"), (72.0, "baixa pressão"), (90.0, "fim")]
    assert segs[1]["fim"] == 90.0
    assert library.tempo(72) == "1:12" and library.tempo(3725) == "1:02:05"
    assert library.slug("Proteção do molde!") == "protecao-do-molde"


def test_minuto_e_o_da_frase_que_responde(tmp_path):
    lib_ = library.Library(str(tmp_path))
    item = lib_.new_item("chy", "v.mp4", "Segurança")
    item["transcricao"] = [{"ini": 0.0, "fim": 2, "texto": "Agora vai"},
                           {"ini": 3.0, "fim": 5, "texto": "vamos entrar na tela de fechamento"},
                           {"ini": 30.0, "fim": 33, "texto": "regular a menor pressão que a máquina permitir"}]
    lib_.save(item)
    hit = lib_.search("por que regular a menor pressão?", ["chy"])[0]
    assert hit["minuto"] == "0:30" and hit["segundos"] == 30
    hits = [{**hit}]
    src = main._sources("No vídeo Segurança, aos 0:03, ele entra na tela de fechamento.", hits)
    assert src[0]["minuto"] == "0:03" and src[0]["segundos"] == 3  # o minuto que ela citou


def test_cliente_ve_e_assiste_mas_so_a_equipe_muda(api, client_as, accounts):
    mae, _, _, ids = api
    item = mae.post("/api/biblioteca/chy?nome=m.pdf&titulo=Manual CHY", content=b"%PDF-1.4 vazio").json()
    cli = client_as("cliente", ids["abc"])
    lst = cli.get(f"/api/biblioteca?machine_id={ids['chy']}").json()
    assert [i["titulo"] for i in lst["itens"]] == ["Manual CHY"] and lst["painel_aberto"] == "chy"
    assert cli.get(f"/api/biblioteca/chy/{item['id']}").status_code == 200
    assert cli.get(f"/api/biblioteca/chy/{item['id']}/arquivo").status_code == 200
    # máquina que não é dele: não revela o painel
    assert cli.get(f"/api/biblioteca?machine_id={ids['br']}").status_code == 404
    # enviar, renomear, legenda, transcrever e apagar: só a equipe
    assert cli.post("/api/biblioteca/chy?nome=x.pdf", content=b"%PDF-1.4 x").status_code == 403
    assert cli.patch(f"/api/biblioteca/chy/{item['id']}", json={"titulo": "x"}).status_code == 403
    assert cli.put(f"/api/biblioteca/chy/{item['id']}/transcricao", content=b"0:01 oi").status_code == 403
    assert cli.post(f"/api/biblioteca/chy/{item['id']}/transcrever").status_code == 403
    assert cli.delete(f"/api/biblioteca/chy/{item['id']}").status_code == 403
    tec = client_as("tecnico")
    assert tec.patch(f"/api/biblioteca/chy/{item['id']}", json={"titulo": "Manual CHY v2"}).status_code == 200
    assert tec.delete(f"/api/biblioteca/chy/{item['id']}").status_code == 204
    details = [r["detail"] for r in accounts.audit() if r["action"] == "cadastro"]
    assert any("enviou" in d and "Manual CHY" in d for d in details)
    assert any("apagou" in d and "Manual CHY v2" in d for d in details)


def test_biblioteca_precisa_de_login(api):
    from tests.conftest import HttpsClient
    assert HttpsClient().get("/api/biblioteca").status_code == 401


@pytest.fixture
def lendo(api, monkeypatch):
    """Envia um documento e segura a leitura do texto no meio, para mexer nele enquanto isso."""
    import threading
    client, _, settings, _ = api
    comecou, segue, gravou = threading.Event(), threading.Event(), threading.Event()
    real, aplica = library.Library.extract_text, library.Library.apply

    def extract(self, item):
        real(self, item)
        comecou.set()
        segue.wait(5)

    def apply(self, *a, **k):
        try:
            return aplica(self, *a, **k)
        finally:
            gravou.set()

    monkeypatch.setattr(library.Library, "extract_text", extract)
    monkeypatch.setattr(library.Library, "apply", apply)
    monkeypatch.setattr(main.app.state, "auvo", None, raising=False)  # não sincroniza o Auvo de verdade
    with client:  # um só loop: a leitura segue viva entre os pedidos
        item = client.post("/api/biblioteca/chy?nome=m.txt&titulo=Manual", content="Ajuste da pressão".encode()).json()
        assert comecou.wait(5)

        def termina():
            segue.set()
            assert gravou.wait(5)
            return client.get("/api/biblioteca").json()["itens"]

        yield client, item["id"], termina


def test_mudar_de_painel_durante_a_leitura_nao_duplica_e_guarda_o_texto(lendo):
    client, id, termina = lendo
    assert client.patch(f"/api/biblioteca/chy/{id}", json={"titulo": "Novo", "familia": "br"}).status_code == 200
    itens = termina()
    assert [(i["familia"], i["titulo"], i["tem_texto"]) for i in itens] == [("br", "Novo", True)]


def test_apagar_durante_a_leitura_nao_ressuscita(lendo):
    client, id, termina = lendo
    assert client.delete(f"/api/biblioteca/chy/{id}").status_code == 204
    assert termina() == []


def test_documento_so_fica_pronto_depois_de_lido(lendo):
    client, id, termina = lendo
    assert client.get(f"/api/biblioteca/chy/{id}").json()["status"] == "aguardando"
    assert [(i["status"], i["tem_texto"]) for i in termina()] == [("pronto", True)]


def test_documento_interrompido_no_meio_e_lido_ao_abrir_a_lista(api):
    client, _, _, _ = api
    li = main._lib()
    item = li.new_item("chy", "guia.txt", "Guia")
    li.file_of(item).write_text("Ajuste da pressão de recalque", encoding="utf-8")
    li.save(item)  # como se o servidor tivesse caído antes de ler
    client.get("/api/biblioteca")
    assert _wait(client, "chy", item["id"])["tem_texto"] is True
