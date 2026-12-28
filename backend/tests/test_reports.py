"""Exportar relatórios (CSV, Excel e PDF)."""
import io
import time
from types import SimpleNamespace

import pytest

from app import reports
from app.machines import Machine, MachineStore
from app.orders import Order
from app.storage import Storage

@pytest.fixture
def rp(tmp_path, monkeypatch, accounts, client_as):
    from app import main
    from app.manager import Fleet
    from app.sources import SimulatedSource

    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("Plásticos ABC").id
    xyz = accounts.add_client("XYZ").id
    mid = store.add(Machine(None, "JM208 B&R", "demo", "127.0.0.1", client_id=abc)).id
    mx = store.add(Machine(None, "Outra", "demo", "127.0.0.2", client_id=xyz)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    c = client_as("cliente", abc)
    st = fleet.runtime(mid).collector.storage
    now = time.time()
    for i in range(0, 3600, 10):
        st.add_samples(now - 3600 + i, {"ProductionCount": 1000.0 + i // 20})
    st.start_stop(now - 1800, "troca_molde", ended=now - 1500)
    st.classify_stop(st.start_stop(now - 900, ended=now - 600), "outro", "faltou energia; voltou às 10h")
    st.add_param_changes(now - 300, [("BackPress", 8.0, 10.5)])
    o = store.add_order(Order(None, "OP-1", "Copinho", 100, mid))
    store.start_order(o.id)
    return SimpleNamespace(c=c, url=f"/api/machines/{mid}/export", mx=mx, mid=mid, cid=abc)


def test_csv_no_formato_do_excel_brasileiro(rp):
    r = rp.c.get(rp.url + "?kind=paradas&format=csv&hours=24")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'filename="relatorio_jm208-b-r_paradas_' in r.headers["content-disposition"]
    text = r.content.decode("utf-8")
    assert text.startswith("﻿")  # BOM: o Excel abre com acento certo
    lines = text.lstrip("﻿").splitlines()
    assert lines[0] == "Início;Fim;Duração (min);Motivo;Planejada;O que aconteceu;Detalhe"
    assert any("Troca de molde" in l and ";5;" in l for l in lines)
    assert any('"faltou energia; voltou às 10h"' in l for l in lines)  # ';' no texto fica entre aspas


def test_excel_completo_tem_uma_aba_por_relatorio(rp):
    from openpyxl import load_workbook

    r = rp.c.get(rp.url + "?kind=completo&format=xlsx&hours=24")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == [reports.KINDS[k] for k in
                             ["resumo", "oee", "producao", "motivos", "paradas", "ordens", "parametros", "alarmes"]]
    resumo = {row[0]: row[1] for row in wb["Resumo"].iter_rows(min_row=2, values_only=True)}
    assert resumo["Máquina"] == "JM208 B&R" and resumo["Cliente"] == "Plásticos ABC"
    assert wb["Ordens de produção"]["A2"].value == "OP-1"
    par = wb["Alteração de parâmetros"]
    assert par["B2"].value == "Contrapressão" and par["D2"].value == 10.5 and par["E2"].value == "BackPress"


def test_pdf(rp):
    r = rp.c.get(rp.url + "?kind=completo&format=pdf&hours=24")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert rp.c.get(rp.url + "?kind=motivos&format=pdf").content[:4] == b"%PDF"


def test_erros(rp):
    assert rp.c.get(rp.url + "?kind=completo&format=csv").status_code == 422
    assert rp.c.get(rp.url + "?kind=xyz&format=csv").status_code == 404
    assert rp.c.get(rp.url + "?kind=paradas&format=doc").status_code == 422


def test_cliente_so_baixa_das_maquinas_dele(rp):
    assert rp.c.get(f"/api/machines/{rp.mx}/export?kind=paradas&format=csv").status_code == 404


def test_download_fica_nos_registros(rp, accounts):
    rp.c.get(rp.url + "?kind=completo&format=xlsx&hours=24")
    [r] = [r for r in accounts.audit() if r["action"] == "relatorio"]
    assert r["machine_id"] == rp.mid and "completo" in r["detail"] and "Excel" in r["detail"]


def test_numero_br_no_csv():
    t = reports.Table("producao", ["Hora", "Valor"], [["x", 12.5], ["y", 3.0], ["z", None]])
    assert reports.to_csv(t).decode("utf-8").lstrip("﻿").splitlines()[1:] == ["x;12,5", "y;3", "z;"]


# ---- logo do cliente no PDF ---------------------------------------------------------------
def _png(w=120, h=40):
    """PNG pequeno de verdade (sem Pillow): faixa laranja."""
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes([255, 106, 19]) * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def _pdf_info(content):
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(content))
    images = sum(len(p.images) for p in r.pages)
    text = "\n".join(p.extract_text() or "" for p in r.pages)
    return images, text


def test_pdf_sem_logo_fica_como_antes(rp):
    images, text = _pdf_info(rp.c.get(rp.url + "?kind=motivos&format=pdf").content)
    assert images == 1 and "CH Pulse" in text and "powered by Chen Hsong" not in text  # logo da Chen Hsong
    assert "Página 1" in text


def test_pdf_leva_o_logo_do_cliente(rp, client_as):
    abc = rp.cid
    assert client_as("mae").put(f"/api/clients/{abc}/logo", content=_png(),
                                headers={"Content-Type": "image/png"}).status_code == 200
    for who in (rp.c, client_as("tecnico")):  # o cliente e a equipe recebem o mesmo PDF
        images, text = _pdf_info(who.get(rp.url + "?kind=completo&format=pdf").content)
        assert images >= 1, "o logo do cliente deveria estar no PDF"
        assert "CH Pulse · powered by Chen Hsong" in text


def test_pdf_com_logo_quebrado_nao_falha():
    body = reports.to_pdf("M", "período", [reports.Table("x", ["A"], [[1]], title="T")],
                          logo=b"\x89PNG\r\n\x1a\nlixo", powered_by=True)
    assert body[:4] == b"%PDF"


def test_pdf_mostra_e_comercial_e_sinais_como_texto():
    t = [reports.Table("x", ["Motivo"], [["molde <A> & B"]], title="Paradas & ajustes")]
    from pypdf import PdfReader
    text = PdfReader(io.BytesIO(reports.to_pdf("JM208 B&R", "ABC & Cia", t))).pages[0].extract_text()
    assert "JM208 B&R" in text and "B&R;" not in text
    assert "molde <A> & B" in text and "Paradas & ajustes" in text
