import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.machines import Machine, MachineStore
from app.manager import MachineManager
from tests.test_api_machines import _settings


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
def api(tmp_path):
    store = MachineStore(str(tmp_path / "m.db"))
    a = store.add(Machine(None, "JM208", "demo", "127.0.0.1")).id
    store.set_active(a)
    settings = _settings(tmp_path)
    settings.ia_provider, settings.ia_api_key, settings.ia_model, settings.ia_base_url = "groq", "chave-teste", "", ""
    main.app.state.manager = MachineManager(store, settings)
    fake = FakeLLM()
    main.app.state.assistant_transport = httpx.MockTransport(fake)
    try:
        with TestClient(main.app) as client:
            yield client, fake, settings
    finally:
        del main.app.state.manager
        del main.app.state.assistant_transport


def test_status(api):
    client, _, settings = api
    st = client.get("/api/assistant/status").json()
    assert st["configured"] is True and st["provider"] == "groq" and st["model"] == "openai/gpt-oss-120b"
    assert "producao" in st["tools"] and "perifericos" in st["tools"]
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
    fake.calls = [(t.name, {}) for t in main.ASSISTANT_TOOLS] + [("nao_existe", {}), ("producao", {"horas": "abc", "x": 1})]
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
