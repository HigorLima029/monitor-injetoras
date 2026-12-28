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


# ---- questionários preenchidos pelos técnicos ----
def _quest(**respostas):
    return [{"itemId": "1", "questionnaireDescription": "Ficha", "answers": [
        {"questionId": i, "questionDescription": p, "reply": r} for i, (p, r) in enumerate(respostas.items())]}]


FICHA = {"Motivo do chamado/ Sintomas": "Rosca não recua na dosagem", "Serviços Executados": "Substituída a válvula proporcional e refeito o zero do transdutor",
         "Elétrico ": "Sinal do transdutor oscilando", "Processo ": "Sim", "VERIFICAR CONECTORES / BORNEIRAS DO PAINEL ": "OK",
         "Almoço ": "Restaurante do Zeca 45,00", "R+S+T": "380", "Acompanhante": "Jucelino Prates",
         "Fotos del servicio ejecutado": "https://auvo.example/foto.jpg", "NÚMERO DE SÉRIE ": "XK99812"}


def test_questionario_vira_problema_e_solucao(store):
    store.upsert([from_api(_task(1, orientation="Visita", report="", questionnaires=_quest(**FICHA)))])
    achado = ServicesBase(store).search("rosca não recua dosagem")[0]
    assert "Rosca não recua" in achado["pedido"]
    assert "válvula proporcional" in achado["servico"] and "Elétrico: Sinal do transdutor" in achado["servico"]


def test_so_guarda_resposta_tecnica(store):
    store.upsert([from_api(_task(1, questionnaires=_quest(**FICHA)))])
    guardado = json.dumps([dict(r) for r in store.db.execute("SELECT * FROM auvo_tasks")], ensure_ascii=False)
    for x in ("Zeca", "Jucelino", "foto.jpg", "XK99812", "380", "Processo", "BORNEIRAS"):
        assert x not in guardado, x


@pytest.mark.parametrize("q", [None, [], [{"answers": None}], [{"answers": [{"questionDescription": None, "reply": None}, None]}],
                               [{"answers": [{"questionDescription": "Serviços Executados", "reply": ["Trocado o filtro", "Limpeza"]}]}]])
def test_questionario_vazio_ou_estranho_nao_quebra(store, q):
    assert store.upsert([from_api(_task(1, questionnaires=q))]) == 1


def test_banco_antigo_ganha_as_colunas_e_busca_tudo_de_novo_uma_vez(tmp_path):
    import sqlite3
    p = str(tmp_path / "velho.db")
    db = sqlite3.connect(p)
    db.executescript("""CREATE TABLE auvo_tasks (task_id INTEGER PRIMARY KEY, creation_date TEXT, task_date TEXT, task_type TEXT,
        responsible TEXT, customer_id INTEGER, customer TEXT, orientation TEXT, report TEXT, pendency TEXT, finished INTEGER,
        task_url TEXT, last_update TEXT, synced_at REAL);
        CREATE TABLE auvo_meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO auvo_meta VALUES ('backfill_days','365'), ('last_sync','1');""")
    db.commit(); db.close()
    pedidos = []

    class Cli:
        def iter_tasks(self, start, end):
            pedidos.append(start)
            return [_task(1, questionnaires=_quest(**FICHA))]

    for _ in range(2):  # reinicia o Monitor duas vezes
        s = AuvoStore(p)
        assert AuvoSync(Cli(), s, backfill_days=365, recent_days=30, today=lambda: date(2026, 11, 25)).run()["ok"]
        s.close()
    assert pedidos == ["2025-11-25", "2026-10-26"]


def test_texto_em_maiusculas_tira_o_nome_e_deixa_o_servico():
    out = redact("OPERADOR CLAUDINEI INFORMOU QUE A BOMBA PAROU. TÉCNICO TROCOU O TERMOPAR DA ZONA 3")
    assert "CLAUDINEI" not in out and "INFORMOU QUE A BOMBA PAROU" in out and "TROCOU O TERMOPAR DA ZONA 3" in out


@pytest.mark.parametrize("nome", ["LINDOMAR", "ADEMIR", "ORLANDO", "CONRADO", "JURACIA"])
def test_nome_em_maiusculas_parecido_com_verbo_sai(nome):
    assert nome not in redact(f"FALEI COM O OPERADOR {nome} SOBRE A BOMBA")


def test_acha_o_mesmo_defeito_com_outra_forma_da_palavra(store):
    store.upsert([from_api(_task(1, orientation="Dosagem não recua", report="Trocada a válvula proporcional e refeito o zero do transdutor.")),
                  from_api(_task(2, orientation="Visita", report="Pode ser feito o treinamento quando o cliente quiser, está tudo certo."))])
    kb = ServicesBase(store)
    assert [h["task_id"] for h in kb.search("a máquina não está recuando quando dosa, o que pode ser?")] == [1]


def test_ela_e_orientada_a_contar_o_que_resolveu(chat):
    ask, cliente, client_as = chat
    _, equipe = ask(client_as("tecnico"))
    assert "em casos parecidos, resolveu" in equipe and "junto com o manual" in equipe
    _, sent = ask(cliente)
    assert "costuma resolver" in sent and "em casos parecidos, resolveu" not in sent
