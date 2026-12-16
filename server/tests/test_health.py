from fastapi.testclient import TestClient

from recorder import __version__
from recorder.api.main import create_app


def test_healthz() -> None:
    response = TestClient(create_app()).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["version"] == __version__


def test_assets_are_vendored() -> None:
    client = TestClient(create_app())
    for name in ("htmx.min.js", "pico.min.css", "app.css"):
        assert client.get(f"/static/{name}").status_code == 200
