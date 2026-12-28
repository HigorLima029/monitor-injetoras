"""Senhora Chen consultando os serviços do Auvo. O que importa: nenhum nome, contato, data ou link
sai para a IA, e só a equipe vê de qual serviço veio."""
import json
from datetime import date

import pytest

from app import main
from app.auvo_store import AuvoStore, AuvoSync, from_api
from app.services_kb import MIN_REPORT, ServicesBase, redact
from tests.test_assistant import FakeLLM, api  # noqa: F401  (fixture)


def _task(i, **kw):
    t = {"taskID": i, "taskDate": f"2026-11-{i:02d}T09:00:00", "taskTypeDescription": "Corretiva",
         "userToName": "Gustavo Pereira", "customerId": i, "customerDescription": "TRAUEN PLASTICOS LTDA",
         "orientation": "Zona 3 não aquece", "pendency": "", "finished": True, "taskUrl": f"https://auvo.example/t/{i}",
         "report": "Zona 3 do canhão não aquecia. Trocado o termopar e refeito o conector da resistência; testado."}
    t.update(kw)
    return t


SUJO = ("Atendido na Trauen com o Sr. Roberto, tel (11) 98765-4321, email joao@trauen.com.br, CNPJ 12.345.678/0001-90, "
        "Rua das Flores, 120. Gustavo e Márcia trocaram o termopar da zona 3 no dia 12/11/2026. NF 4455, "
        "número de série ABC12345. Ver https://auvo.example/x. Plásticos ficaram bons, pressão em 85 bar.")


@pytest.fixture
def store(tmp_path):
    s = AuvoStore(str(tmp_path / "auvo.db"))
    yield s
    s.close()


def test_tira_tudo_que_identifica_e_deixa_a_parte_tecnica():
    out = redact(SUJO, customers=["TRAUEN PLASTICOS LTDA"], people=["Gustavo Pereira", "Marcia Souza"])
    low = out.lower()
    for x in ("trauen", "roberto", "98765", "joao", "12.345", "flores", "gustavo", "márcia", "marcia", "12/11", "4455",
              "abc12345", "http", "auvo"):
        assert x not in low, (x, out)
    for x in ("termopar da zona 3", "85 bar", "Plásticos ficaram bons"):
        assert x in out, (x, out)


def test_busca_acha_o_caso_e_ignora_relato_vazio_ou_aberto(store):
    store.upsert([from_api(_task(1)), from_api(_task(2, report="ok")),
                  from_api(_task(3, orientation="Vazamento", report="Vazamento de óleo na bomba, trocado o retentor da bomba principal.")),
                  from_api(_task(4, finished=False))])
    kb = ServicesBase(store)
    achados = kb.search("zona 3 não esquenta termopar")
    assert [h["task_id"] for h in achados] == [1]
    assert "termopar" in achados[0]["servico"] and len("ok") < MIN_REPORT
    assert kb.search("receita de bolo de cenoura") == []
    store.upsert([from_api(_task(5, report="Zona 3 sem aquecer: termopar rompido, substituído e calibrado o controlador."))])
    assert {h["task_id"] for h in kb.search("zona 3 termopar")} == {1, 5}  # serviço novo entra sozinho


@pytest.fixture
def chat(api, store, monkeypatch, client_as):  # noqa: F811
    client, fake, _ = api
    store.upsert([from_api(_task(1, report=SUJO))])
    monkeypatch.setattr(main.app.state, "auvo", AuvoSync(None, store, today=lambda: date(2026, 11, 25)), raising=False)
    fake.calls = [("servicos_anteriores", {"busca": "zona 3 termopar"})]

    def ask(who):
        fake.requests.clear()
        r = who.post("/api/assistant/chat", json={"messages": [{"role": "user", "content": "A zona 3 está com defeito, termopar?"}]})
        assert r.status_code == 200, r.text
        return r.json(), json.dumps([x["body"] for x in fake.requests], ensure_ascii=False).lower()

    return ask, client, client_as


SEGREDOS = ("trauen", "roberto", "gustavo", "98765", "auvo.example", "2026-11-01", "12/11/2026")


def test_nada_que_identifica_vai_para_a_ia(chat):
    ask, cliente, client_as = chat
    for who in (cliente, client_as("tecnico"), client_as("mae")):
        _, sent = ask(who)
        assert "termopar da zona 3" in sent  # o conhecimento foi
        assert not [s for s in SEGREDOS if s in sent]


def test_cliente_recebe_so_a_resposta(chat):
    ask, cliente, _ = chat
    data, sent = ask(cliente)
    assert "servicos" not in data and "servicos_anteriores" not in data["tools_used"]
    assert not [s for s in SEGREDOS if s in json.dumps(data).lower()]
    assert "não diga que veio de um serviço" in sent


def test_equipe_ve_de_qual_servico_veio(chat):
    ask, _, client_as = chat
    for role in ("tecnico", "mae"):
        data, sent = ask(client_as(role))
        assert data["servicos"] == [{"task_id": 1, "data": "2026-11-01", "tipo": "Corretiva",
                                     "cliente": "TRAUEN PLASTICOS LTDA", "tecnico": "Gustavo Pereira",
                                     "url": "https://auvo.example/t/1"}]
        assert "servicos_anteriores" in data["tools_used"] and "não diga que veio de um serviço" not in sent


def test_sem_auvo_continua_funcionando(chat, monkeypatch):
    ask, cliente, _ = chat
    monkeypatch.setattr(main.app.state, "auvo", None, raising=False)
    data, _ = ask(cliente)
    assert data["reply"]


def test_status_do_cliente_nao_mostra_a_consulta_de_servicos(chat):
    _, cliente, client_as = chat
    assert "servicos_anteriores" not in cliente.get("/api/assistant/status").json()["tools"]
    assert "servicos_anteriores" in client_as("tecnico").get("/api/assistant/status").json()["tools"]


def test_nome_de_cliente_com_tarefa_ainda_aberta_tambem_sai(store):
    store.upsert([from_api(_task(1, report="Mesmo defeito visto na Zanplas: termopar da zona 3 rompido, foi trocado.")),
                  from_api(_task(2, customerDescription="ZANPLAS SA", finished=False, report=""))])
    assert "zanplas" not in ServicesBase(store).search("termopar zona 3")[0]["servico"].lower()


def test_aumentar_o_periodo_no_env_busca_as_tarefas_antigas_uma_vez(store):
    pedidos = []

    class Cli:
        def iter_tasks(self, start, end):
            pedidos.append(start)
            return []

    def roda(dias):
        AuvoSync(Cli(), store, backfill_days=dias, recent_days=30, today=lambda: date(2026, 11, 25)).run()

    for dias in (90, 90, 365, 365):
        roda(dias)
    assert pedidos == ["2026-08-27", "2026-10-26", "2025-11-25", "2026-10-26"]


@pytest.mark.parametrize("texto,some,fica", [
    ("Falei com o operador Claudinei e ele mostrou a falha", "Claudinei", "mostrou a falha"),
    ("Acompanhado pelo encarregado Jucelino Prates na troca do sensor", "Prates", "troca do sensor"),
    ("Cliente Zanplas pediu ajuste da pressão", "Zanplas", "ajuste da pressão"),
    ("Contato: Uélinton, manutenção. Trocado o relé", "linton", "Trocado o relé"),
])
def test_nome_fora_da_lista_sai_pelo_contexto(texto, some, fica):
    out = redact(texto)
    assert some not in out and fica in out, out


def test_contexto_nao_come_texto_tecnico():
    for t in ("O cliente informou que a bomba fazia ruído", "O operador relatou alarme na zona 3", "Técnico trocou o termopar"):
        assert redact(t) == t
