"""Exportar relatórios (CSV, Excel e PDF)."""
import io
import time
from types import SimpleNamespace

import pytest

from app import reports
from app.machines import Machine, MachineStore
from app.orders import Order
from app.storage import Storage

ETAPA_B = "Etapa B da junção com a main: esta tela ainda usa a máquina aberta; volta adaptada ao login"


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient

    from app import main
    from app.manager import MachineManager

    store = MachineStore(str(tmp_path / "m.db"))
    store.set_active(store.add(Machine(None, "JM208 B&R", "demo", "127.0.0.1", client="Plásticos ABC")).id)
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=0.05, full_poll_seconds=0.2,
        retention_days=7, vnc_tcp_port=0, vnc_tcp_bind="127.0.0.1", vnc_control_timeout=300,
        vnc_audit_path=None, ads_local_net_id="",
    )
    main.app.state.manager = MachineManager(store, cfg)
    with TestClient(main.app) as c:
        st = main.app.state.manager.collector.storage
        now = time.time()
        for i in range(0, 3600, 10):
            st.add_samples(now - 3600 + i, {"ProductionCount": 1000.0 + i // 20})
        st.start_stop(now - 1800, "troca_molde", ended=now - 1500)
        st.classify_stop(st.start_stop(now - 900, ended=now - 600), "outro", "faltou energia; voltou às 10h")
        st.add_param_changes(now - 300, [("BackPress", 8.0, 10.5)])
        o = store.add_order(Order(None, "OP-1", "Copinho", 100, 1))
        store.start_order(o.id)
        yield c
    del main.app.state.manager


@pytest.mark.skip(reason=ETAPA_B)
def test_csv_no_formato_do_excel_brasileiro(client):
    r = client.get("/api/export?kind=paradas&format=csv&hours=24")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'filename="relatorio_jm208-b-r_paradas_' in r.headers["content-disposition"]
    text = r.content.decode("utf-8")
    assert text.startswith("﻿")  # BOM: o Excel abre com acento certo
    lines = text.lstrip("﻿").splitlines()
    assert lines[0] == "Início;Fim;Duração (min);Motivo;Planejada;O que aconteceu;Detalhe"
    assert any("Troca de molde" in l and ";5;" in l for l in lines)
    assert any('"faltou energia; voltou às 10h"' in l for l in lines)  # ';' no texto fica entre aspas


@pytest.mark.skip(reason=ETAPA_B)
def test_excel_completo_tem_uma_aba_por_relatorio(client):
    from openpyxl import load_workbook

    r = client.get("/api/export?kind=completo&format=xlsx&hours=24")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == [reports.KINDS[k] for k in
                             ["resumo", "oee", "producao", "motivos", "paradas", "ordens", "parametros", "alarmes"]]
    resumo = {row[0]: row[1] for row in wb["Resumo"].iter_rows(min_row=2, values_only=True)}
    assert resumo["Máquina"] == "JM208 B&R" and resumo["Cliente"] == "Plásticos ABC"
    assert wb["Ordens de produção"]["A2"].value == "OP-1"
    assert wb["Alteração de parâmetros"]["D2"].value == 10.5


@pytest.mark.skip(reason=ETAPA_B)
def test_pdf(client):
    r = client.get("/api/export?kind=completo&format=pdf&hours=24")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert client.get("/api/export?kind=motivos&format=pdf").content[:4] == b"%PDF"


@pytest.mark.skip(reason=ETAPA_B)
def test_erros(client):
    assert client.get("/api/export?kind=completo&format=csv").status_code == 422
    assert client.get("/api/export?kind=xyz&format=csv").status_code == 404
    assert client.get("/api/export?kind=paradas&format=doc").status_code == 422


def test_numero_br_no_csv():
    t = reports.Table("producao", ["Hora", "Valor"], [["x", 12.5], ["y", 3.0], ["z", None]])
    assert reports.to_csv(t).decode("utf-8").lstrip("﻿").splitlines()[1:] == ["x;12,5", "y;3", "z;"]
