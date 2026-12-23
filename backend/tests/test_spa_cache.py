"""A página (index.html) não pode ficar guardada no navegador: depois de uma build nova o
navegador precisa buscar a versão nova. Os arquivos de /assets têm hash no nome e podem ficar."""
import pytest

from app import main


@pytest.mark.skipif(not (main.dist / "index.html").exists(), reason="frontend sem build")
def test_index_html_sem_cache(client_as):
    c = client_as("cliente")
    for url in ("/", "/m/1/relatorios"):
        r = c.get(url)
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]
        assert "no-cache" in r.headers.get("cache-control", "")
