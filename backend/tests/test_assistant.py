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
    assert r.status_code == 503 and "IA_API_KEY" in r.json()["detail"]
