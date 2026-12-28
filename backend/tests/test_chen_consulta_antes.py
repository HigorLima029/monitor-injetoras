"""A Senhora Chen não pode responder sobre falha sem pesquisar, nem citar manual que não abriu."""
import json

import httpx
import pytest

from app.assistant import needs_manual
from tests.test_assistant import api  # noqa: F401  (fixture)


@pytest.mark.parametrize("q", [
    "A rosca não está recuando na dosagem, o que pode ser?", "a zona 3 não esquenta", "o molde nao ta fechando",
    "A IHM perdeu comunicação com a máquina, já resolvemos algo parecido?", "qual a causa mais comum de peça falhada?",
    "a máquina tá fazendo barulho estranho", "a bomba está vazando", "a temperatura não sobe"])
def test_pergunta_de_defeito_sempre_pesquisa(q):
    assert needs_manual(q)


@pytest.mark.parametrize("q", ["Quanto produziu hoje?", "Me mostra o dashboard das últimas 24 horas", "oi, tudo bem?",
                               "Qual máquina rendeu mais na semana?", "Qual o OEE do turno?"])
def test_pergunta_de_producao_nao_pesquisa_a_toa(q):
    assert not needs_manual(q)


def _roteiro(monkeypatch, *respostas):
    from app import main
    pedidos, fila = [], list(respostas)

    def llm(request):
        pedidos.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": fila.pop(0)}}]})

    monkeypatch.setattr(main.app.state, "assistant_transport", httpx.MockTransport(llm), raising=False)
    return pedidos


def _pergunta(client, texto):
    r = client.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": texto}]})
    assert r.status_code == 200, r.text
    return r.json()


def test_citou_o_manual_sem_abrir_pesquisa_e_responde_de_novo(api, monkeypatch):  # noqa: F811
    pedidos = _roteiro(monkeypatch, "Conforme o manual, o acesso é pelo software próprio.", "Não achei isso no manual.")
    d = _pergunta(api[0], "sabe me dizer se o inovance tem vnc ?")
    assert d["reply"] == "Não achei isso no manual." and "manual_chen_hsong" in d["tools_used"]
    assert any(m["role"] == "tool" for m in pedidos[1]["messages"])
    assert not any("Conforme o manual, o acesso" in str(m.get("content")) for m in pedidos[1]["messages"])


def test_modo_manual_da_maquina_nao_dispara_pesquisa(api, monkeypatch):  # noqa: F811
    pedidos = _roteiro(monkeypatch, "A máquina está em modo manual.")
    assert _pergunta(api[0], "Quanto produziu?")["tools_used"] == [] and len(pedidos) == 1


def test_resposta_sai_sem_asteriscos(api, monkeypatch):  # noqa: F811
    _roteiro(monkeypatch, "Código e texto **exato** do alarme.")
    assert _pergunta(api[0], "Quanto produziu?")["reply"] == "Código e texto exato do alarme."
