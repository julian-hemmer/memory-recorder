from fastapi.testclient import TestClient

from recorder import __version__
from recorder.api.main import create_app


def test_healthz() -> None:
    response = TestClient(create_app()).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["version"] == __version__


def test_index_renders_with_vendored_assets() -> None:
    client = TestClient(create_app())
    page = client.get("/")
    assert page.status_code == 200
    assert "memory-recorder" in page.text
    assert client.get("/static/htmx.min.js").status_code == 200
