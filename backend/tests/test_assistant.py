import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from tests.test_api_machines import _settings


MANUAL = """ESPECIALISTA

Orientação para o atendimento
1. Comece com o sintoma e o estado da máquina, peça o código exato do alarme.
3. Para o operador, limite a orientação remota a verificações de leitura.

# Alarmes por controlador e drive

Fonte dos dois recortes: Manuais_geral.pdf.

## B&R SmartMold 9

| 581 | 8 tempo de ciclo excedido · 9 tempo de ejeção excedido · 13 nível baixo de lubrificante principal · 14 filtro de óleo sujo |

## Inovance ES810

| E.400.0 | Sobretensão no circuito principal | 893, descrição 902 |

# JM MK6 PRO

Fonte original: ChenHsong JM MK6PRO(2).pdf.

## Página PDF 9

```text
JM208-MK6 PRO   Força de fechamento   kN   2080
Diâmetro da rosca   mm   40   45   50
```
"""


class FakeLLM:
    """Imita /chat/completions: na 1a chamada pede ferramentas, na 2a responde com texto."""

    def __init__(self, calls=None, status=200):
        self.requests: list[dict] = []
        self.calls = calls if calls is not None else [("producao", {"horas": 8}), ("paradas", {})]
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append({"url": str(request.url), "auth": request.headers.get("authorization"), "body": body})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "x"})
        if any(m["role"] == "tool" for m in body["messages"]):
            tool_out = [m["content"] for m in body["messages"] if m["role"] == "tool"]
            return httpx.Response(200, json={"choices": [{"message": {
                "role": "assistant", "content": f"Nas últimas 8 h: {len(tool_out)} consultas feitas."}}]})
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": f"c{i}", "type": "function",
                            "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(self.calls)],
        }}]})


@pytest.fixture
def api(tmp_path, monkeypatch, accounts, client_as):
    """Cliente da ABC logado; ele vê só a JM208 (a máquina da XYZ existe, mas não para ele)."""
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    store.add(Machine(None, "JM208", "demo", "127.0.0.1", client_id=abc))
    store.add(Machine(None, "Outra XYZ", "demo", "127.0.0.2", client_id=xyz))
    settings = _settings(tmp_path)
    settings.ia_provider, settings.ia_api_key, settings.ia_model, settings.ia_base_url = "groq", "chave-teste", "", ""
    settings.ia_limite_dia_cliente = 0
    kb = tmp_path / "conhecimento"
    kb.mkdir()
    (kb / "manual.txt").write_text(MANUAL, encoding="utf-8")
    settings.conhecimento_dir = str(kb)
    settings.biblioteca_dir = str(tmp_path / "biblioteca")
    monkeypatch.setattr(main.app.state, "fleet", Fleet(store, settings), raising=False)
    fake = FakeLLM()
    monkeypatch.setattr(main.app.state, "assistant_transport", httpx.MockTransport(fake), raising=False)
    client = client_as("cliente", abc)
    client.ids = {"abc": abc, "xyz": xyz, "store": store}
    yield client, fake, settings


def test_status(api):
    client, _, settings = api
    st = client.get("/api/assistant/status").json()
    assert st["configured"] is True and st["provider"] == "groq" and st["model"] == "openai/gpt-oss-120b"
    assert "producao" in st["tools"] and "comparar_maquinas" in st["tools"]
    settings.ia_api_key = ""
    assert client.get("/api/assistant/status").json()["configured"] is False


def test_conversa_com_ferramentas(api):
    client, fake, _ = api
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "Quanto produziu?"}]})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["tools_used"] == ["producao", "paradas"] and "8 h" in data["reply"]
    first, second = fake.requests
    assert first["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert first["auth"] == "Bearer chave-teste"
    assert {t["function"]["name"] for t in first["body"]["tools"]} >= {"estado_atual", "oee", "ordens"}
    system = first["body"]["messages"][0]["content"]
    assert "Senhora Chen" in system and "JM208" in system
    tool_msgs = [m for m in second["body"]["messages"] if m["role"] == "tool"]
    prod = json.loads(tool_msgs[0]["content"])
    assert prod["periodo_h"] == 8 and "pecas_produzidas" in prod
    assert "por_motivo" in json.loads(tool_msgs[1]["content"])


def test_todas_as_ferramentas_rodam(api):
    client, fake, _ = api
    fake.calls = [(t.name, {"busca": "ejeção"} if t.name == "manual_chen_hsong" else {})
                  for t in main.ASSISTANT_TOOLS] + [("nao_existe", {}), ("producao", {"horas": "abc", "x": 1})]
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "Resumo geral"}]})
    assert r.status_code == 200, r.text
    tool_msgs = [m for m in fake.requests[-1]["body"]["messages"] if m["role"] == "tool"]
    outs = [json.loads(m["content"]) for m in tool_msgs]
    assert len(outs) == len(main.ASSISTANT_TOOLS) + 2
    for name, out in zip([t.name for t in main.ASSISTANT_TOOLS], outs):
        assert "erro" not in out, (name, out)
    assert "ferramenta desconhecida" in outs[-2]["erro"]
    assert outs[-1]["periodo_h"] == 8  # argumento inválido volta ao padrão; argumento extra ignorado


@pytest.mark.parametrize("status,msg", [(429, "Limite"), (401, "chave"), (500, "erro 500")])
def test_erros_da_api_viram_mensagem(api, status, msg):
    client, fake, _ = api
    fake.status = status
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]})
    assert r.status_code == 503 and msg in r.json()["detail"]


def test_sem_chave_ou_sem_pergunta(api):
    client, _, settings = api
    assert client.post("/api/assistant/chat", json={"messages": [{"role": "assistant", "content": "oi"}]}).status_code == 503
    settings.ia_api_key = ""
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]})
    assert r.status_code == 503 and "_API_KEY" in r.json()["detail"]


class Router:
    """Transporte falso com uma resposta por provedor (pelo host da URL)."""

    def __init__(self, by_host):
        self.by_host = by_host
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.by_host[request.url.host](request)


def _ok(text):
    return lambda req: httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}}]})


def _use(api, provider, keys, transport):
    client, _, settings = api
    settings.ia_provider, settings.ia_api_key, settings.ia_keys = provider, "", keys
    main.app.state.assistant_transport = httpx.MockTransport(transport)
    return client


def test_openai_principal_sem_temperatura(api):
    r = Router({"api.openai.com": _ok("Tudo certo.")})
    client = _use(api, "openai,groq", {"openai": "sk-1", "groq": "gsk-1"}, r)
    st = client.get("/api/assistant/status").json()
    assert st["provider"] == "openai" and st["providers"] == ["openai", "groq"] and st["voice"] is True
    data = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]}).json()
    assert data["provider"] == "openai" and data["reply"] == "Tudo certo."
    body = json.loads(r.requests[0].content)
    assert r.requests[0].headers["authorization"] == "Bearer sk-1" and "temperature" not in body


def test_reserva_quando_o_principal_falha(api):
    r = Router({"api.openai.com": lambda req: httpx.Response(429, json={}), "api.groq.com": _ok("Pelo Groq.")})
    client = _use(api, "openai,groq", {"openai": "sk-1", "groq": "gsk-1"}, r)
    data = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]}).json()
    assert data["provider"] == "groq" and data["reply"] == "Pelo Groq."
    assert [q.url.host for q in r.requests] == ["api.openai.com", "api.groq.com"]


def test_os_dois_falham_mostra_os_dois_erros(api):
    r = Router({"api.openai.com": lambda req: httpx.Response(401, json={}),
                "api.groq.com": lambda req: httpx.Response(429, json={})})
    client = _use(api, "openai,groq", {"openai": "sk-1", "groq": "gsk-1"}, r)
    resp = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]})
    assert resp.status_code == 503
    assert "OPENAI_API_KEY" in resp.json()["detail"] and "groq" in resp.json()["detail"]


def test_provedor_sem_chave_fica_de_fora(api):
    r = Router({"api.groq.com": _ok("Só Groq.")})
    client = _use(api, "openai,groq", {"groq": "gsk-1"}, r)
    assert client.get("/api/assistant/status").json()["providers"] == ["groq"]
    assert client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]}).json()["provider"] == "groq"


def test_transcricao_de_voz(api):
    def stt(req):
        assert req.url.path.endswith("/audio/transcriptions")
        assert b"gpt-4o-mini-transcribe" in req.content and b'name="language"' in req.content
        return httpx.Response(200, json={"text": " Quanto produziu hoje? "})
    r = Router({"api.openai.com": stt})
    client = _use(api, "openai,groq", {"openai": "sk-1", "groq": "gsk-1"}, r)
    resp = client.post("/api/assistant/transcribe", content=b"\x1a\x45audio",
                       headers={"content-type": "audio/webm;codecs=opus"})
    assert resp.status_code == 200 and resp.json() == {"text": "Quanto produziu hoje?"}


def test_transcricao_reserva_e_erros(api):
    r = Router({"api.openai.com": lambda req: httpx.Response(500, json={}),
                "api.groq.com": lambda req: httpx.Response(200, json={"text": "oi"})})
    client = _use(api, "openai,groq", {"openai": "sk-1", "groq": "gsk-1"}, r)
    assert client.post("/api/assistant/transcribe", content=b"x").json()["text"] == "oi"
    assert b"whisper-large-v3-turbo" in r.requests[-1].content
    assert client.post("/api/assistant/transcribe", content=b"").status_code == 503
    client = _use(api, "openrouter", {"openrouter": "or-1"}, r)
    resp = client.post("/api/assistant/transcribe", content=b"x")
    assert resp.status_code == 503 and "voz" in resp.json()["detail"].lower()


def test_manual_chen_hsong(api):
    client, fake, _ = api
    fake.calls = [("manual_chen_hsong", {"busca": "alarme 9 ejeção", "familia": "B&R SmartMold 9"}),
                  ("manual_chen_hsong", {"busca": "E.400.0"}),
                  ("manual_chen_hsong", {"busca": "força de fechamento JM208", "familia": "JM MK6 PRO"}),
                  ("manual_chen_hsong", {"busca": "xyzw"})]
    assert client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "consulta o manual"}]}).status_code == 200
    outs = [json.loads(m["content"]) for m in fake.requests[-1]["body"]["messages"] if m["role"] == "tool"]
    first = outs[0]["trechos"][0]
    assert first["secao"] == "B&R SmartMold 9" and "ejeção" in first["trecho"] and first["arquivo_original"] == "Manuais_geral.pdf"
    assert outs[1]["trechos"][0]["secao"] == "Inovance ES810"
    pro = outs[2]["trechos"][0]
    assert pro["documento"] == "JM MK6 PRO" and pro["secao"] == "Página PDF 9" and "```" not in pro["trecho"]
    assert "nada encontrado" in outs[3]["resultado"]
    st = client.get("/api/assistant/status").json()
    assert st["knowledge"] == ["Alarmes por controlador e drive", "JM MK6 PRO"]


def test_sem_manuais_avisa(api, tmp_path):
    client, fake, settings = api
    settings.conhecimento_dir = str(tmp_path / "nao-existe")
    fake.calls = [("manual_chen_hsong", {"busca": "alarme"})]
    client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "alarme?"}]})
    out = json.loads([m for m in fake.requests[-1]["body"]["messages"] if m["role"] == "tool"][0]["content"])
    assert "CONHECIMENTO_DIR" in out["erro"]


def test_prompt_conhece_o_criador(api):
    client, fake, _ = api
    fake.calls = []
    client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "quem te criou?"}]})
    system = fake.requests[-1]["body"]["messages"][0]["content"]
    assert "Higor" in system and "manual_chen_hsong" in system
    assert "Guia de atendimento" in system and "verificações de leitura" in system
    assert "dados simulados" in system  # tipo de conexão da máquina aberta


def test_pergunta_de_falha_busca_no_manual_primeiro(api):
    client, fake, _ = api
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "estou com alarme de ejeção, o que faço?"}]})
    assert r.json()["tools_used"] == ["manual_chen_hsong"]
    first = fake.requests[0]["body"]
    assert first["tool_choice"] == "auto"  # nada de forçar ferramenta (o Groq recusava)
    pre = [m for m in first["messages"] if m["role"] == "tool"]
    assert len(pre) == 1 and pre[0]["name"] == "manual_chen_hsong" and "trechos" in json.loads(pre[0]["content"])
    system = first["messages"][0]["content"]
    assert "NÃO é a causa da falha" in system and "acionar a parada de emergência" in system


def test_openai_sem_credito_avisa_certo(api):
    r = Router({"api.openai.com": lambda req: httpx.Response(429, json={"error": {"code": "insufficient_quota"}})})
    client = _use(api, "openai", {"openai": "sk-1"}, r)
    resp = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]})
    assert resp.status_code == 503 and "sem crédito" in resp.json()["detail"]


def test_pergunta_de_dados_nao_forca_o_manual(api):
    client, fake, _ = api
    client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "Quanto produziu hoje?"}]})
    assert not [m for m in fake.requests[0]["body"]["messages"] if m["role"] == "tool"]


def test_voz_natural_openai_e_reserva(api, monkeypatch):
    client, _, settings = api
    from app import tts

    async def edge_fora(text, voice):
        raise tts.TTSError("edge: sem rede")
    monkeypatch.setattr(tts, "_edge", edge_fora)

    def speech(req):
        body = json.loads(req.content)
        assert req.url.path == "/v1/audio/speech" and body["voice"] and "*" not in body["input"]
        assert "página 583" in body["input"]
        return httpx.Response(200, content=b"ID3mp3")
    main.app.state.assistant_transport = httpx.MockTransport(Router({"api.openai.com": speech}))
    settings.ia_tts, settings.ia_tts_voice, settings.ia_keys = "edge,openai", "", {"openai": "sk-1"}
    r = client.post("/api/assistant/speak", json={"text": "**Alarme 29** (p. 583)\n- verifique a IHM"})
    assert r.status_code == 200 and r.content == b"ID3mp3" and r.headers["x-voz"] == "openai"
    settings.ia_tts = "edge"
    r = client.post("/api/assistant/speak", json={"text": "oi"})
    assert r.status_code == 503 and "edge" in r.json()["detail"]


def test_voz_edge(api, monkeypatch):
    client, _, settings = api
    from app import tts
    seen = {}

    async def edge_ok(text, voice):
        seen.update(text=text, voice=voice)
        return b"mp3"
    monkeypatch.setattr(tts, "_edge", edge_ok)
    settings.ia_tts, settings.ia_tts_voice = "edge,openai", "pt-BR-FranciscaNeural"
    r = client.post("/api/assistant/speak", json={"text": "O OEE do turno"})
    assert r.status_code == 200 and r.headers["x-voz"] == "edge"
    assert seen == {"text": "O O E E do turno", "voice": "pt-BR-FranciscaNeural"}


def test_voz_em_streaming_e_cache(api, monkeypatch):
    client, _, settings = api
    from app import tts
    tts._cache.clear()
    calls = []

    async def chunks(text, voice):
        calls.append(text)
        for part in (b"aa", b"bb", b"cc"):
            yield part
    monkeypatch.setattr(tts, "_edge_chunks", chunks)
    settings.ia_tts, settings.ia_tts_voice = "edge", ""
    r = client.get("/api/assistant/speak", params={"t": "Alarme 29 (p. 583)"})
    assert r.status_code == 200 and r.content == b"aabbcc" and r.headers["x-voz"] == "edge"
    r = client.get("/api/assistant/speak", params={"t": "Alarme 29 (p. 583)"})
    assert r.content == b"aabbcc" and r.headers["x-voz"] == "cache" and len(calls) == 1


def test_voz_em_streaming_reserva_antes_do_primeiro_pedaco(api, monkeypatch):
    client, _, settings = api
    from app import tts
    tts._cache.clear()

    async def quebrado(text, voice):
        raise tts.TTSError("edge: sem rede")
        yield b""
    monkeypatch.setattr(tts, "_edge_chunks", quebrado)
    main.app.state.assistant_transport = httpx.MockTransport(
        Router({"api.openai.com": lambda req: httpx.Response(200, content=b"mp3openai")}))
    settings.ia_tts, settings.ia_keys = "edge,openai", {"openai": "sk-1"}
    r = client.get("/api/assistant/speak", params={"t": "oi de novo"})
    assert r.content == b"mp3openai" and r.headers["x-voz"] == "openai"
    settings.ia_tts = "edge"
    tts._cache.clear()
    assert client.get("/api/assistant/speak", params={"t": "outra"}).status_code == 503


def test_groq_tool_use_failed_tenta_de_novo(api):
    client, fake, _ = api
    falhas = {"n": 0}
    original = fake.__call__

    def flaky(request):
        if falhas["n"] < 2:
            falhas["n"] += 1
            return httpx.Response(400, json={"error": {"code": "tool_use_failed", "message": "Failed to call a function"}})
        return original(request)
    main.app.state.assistant_transport = httpx.MockTransport(flaky)
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "Quanto produziu?"}]})
    assert r.status_code == 200, r.text and falhas["n"] == 2
    assert "8 h" in r.json()["reply"]

    falhas["n"] = -10  # falha sempre: desiste com mensagem clara
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "Quanto produziu?"}]})
    assert r.status_code == 503 and "Pergunte de novo" in r.json()["detail"]


def _ask(client, text="Quanto produziu?", **extra):
    return client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": text}], **extra})


def test_cliente_nao_pergunta_sobre_maquina_de_outro(api):
    client, fake, _ = api
    store = client.ids["store"]
    outra = next(m.id for m in store.list() if m.name == "Outra XYZ")
    assert _ask(client, machine_id=outra).status_code == 404
    assert fake.requests == []  # nem chegou a chamar a IA


def test_comparar_so_mostra_as_maquinas_do_cliente(api):
    client, fake, _ = api
    fake.calls = [("comparar_maquinas", {"periodo": "24h"})]
    assert _ask(client, "qual rendeu mais?").status_code == 200
    out = json.loads([m for m in fake.requests[-1]["body"]["messages"] if m["role"] == "tool"][0]["content"])
    assert "Outra XYZ" not in json.dumps(out, ensure_ascii=False)


def test_equipe_sem_maquina_escolhida(api, client_as):
    _, fake, _ = api
    mae = client_as("mae")
    fake.calls = [("producao", {}), ("comparar_maquinas", {})]
    r = _ask(mae, "resumo da fábrica")
    assert r.status_code == 200, r.text
    first = fake.requests[0]["body"]["messages"][0]["content"]
    assert "nenhuma máquina escolhida" in first
    outs = [json.loads(m["content"]) for m in fake.requests[-1]["body"]["messages"] if m["role"] == "tool"]
    assert "escolher a máquina" in outs[0]["erro"] and "erro" not in outs[1]


def test_cada_pergunta_fica_nos_registros(api, accounts):
    client, _, _ = api
    _ask(client)
    [r] = [r for r in accounts.audit() if r["action"] == "assistente"]
    assert "JM208" in r["detail"] and r["client_id"] == client.ids["abc"]
    assert "Quanto produziu" not in r["detail"]  # o texto da pergunta não vai para os registros


def test_limite_por_dia_so_para_cliente(api, client_as):
    client, _, settings = api
    settings.ia_limite_dia_cliente = 1
    assert _ask(client).status_code == 200
    r = _ask(client)
    assert r.status_code == 429 and "limite" in r.json()["detail"].lower()
    mae = client_as("mae")
    store = client.ids["store"]
    jm = next(m.id for m in store.list() if m.name == "JM208")
    assert _ask(mae, machine_id=jm).status_code == 200 and _ask(mae, machine_id=jm).status_code == 200
    settings.ia_limite_dia_cliente = 0  # 0 = sem limite
    assert _ask(client).status_code == 200


def test_precisa_estar_logado(api):
    from tests.conftest import HttpsClient
    anon = HttpsClient()
    assert anon.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]}).status_code == 401
    assert anon.get("/api/assistant/status").status_code == 401


_GROQ_TPM = ("Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` service tier `on_demand` "
             "on tokens per minute (TPM): Limit 8000, Used 6000, Requested 3500. Please try again in {wait}. "
             "Need more tokens? Upgrade to Dev Tier today at https://console.groq.com/settings/billing")


def test_limite_por_minuto_do_groq_nao_vira_falta_de_credito(api):
    r = Router({"api.groq.com": lambda req: httpx.Response(
        429, json={"error": {"message": _GROQ_TPM.format(wait="45s"), "code": "rate_limit_exceeded"}})})
    client = _use(api, "groq", {"groq": "gsk-1"}, r)
    resp = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]})
    assert resp.status_code == 503
    assert "sem crédito" not in resp.json()["detail"] and "Limite" in resp.json()["detail"]


def test_limite_por_minuto_curto_espera_e_tenta_de_novo(api):
    calls = []

    def groq(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": {"message": _GROQ_TPM.format(wait="0.05s"),
                                                       "code": "rate_limit_exceeded"}})
        return _ok("Agora foi.")(req)

    client = _use(api, "groq", {"groq": "gsk-1"}, Router({"api.groq.com": groq}))
    data = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "oi"}]}).json()
    assert data["reply"] == "Agora foi." and len(calls) == 2
