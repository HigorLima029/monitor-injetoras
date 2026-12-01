import pytest


@pytest.fixture(autouse=True)
def _auvo_desligado():
    """Os testes nunca falam com o Auvo de verdade, mesmo com a chave no .env de quem roda."""
    from app import main
    main.app.state.auvo = None
    yield
    main.app.state.auvo = None
