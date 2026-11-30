import pytest
from httpx import ASGITransport, AsyncClient

from backend import main


@pytest.fixture
def dist(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>spa</html>")
    (tmp_path / "logo-mark.svg").write_text("<svg/>")
    (tmp_path.parent / "secret.txt").write_text("secret")
    monkeypatch.setattr(main, "_DIST_DIR", tmp_path)
    monkeypatch.setattr(main, "_INDEX_HTML", tmp_path / "index.html")
    return tmp_path


async def _get(path: str):
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as c:
        return await c.get(path)


async def test_root_level_public_file_is_served_not_the_spa(dist):
    r = await _get("/logo-mark.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")


async def test_unknown_path_falls_back_to_spa(dist):
    r = await _get("/p/1/d/2")
    assert r.text == "<html>spa</html>"


def test_path_traversal_does_not_escape_dist(dist):
    # Called directly: an HTTP client normalizes "../" before the route sees it.
    assert main._serve_spa("../secret.txt").path == dist / "index.html"


def test_directory_and_nul_paths_fall_back_to_spa(dist):
    (dist / "assets").mkdir()
    assert main._serve_spa("assets").path == dist / "index.html"
    assert main._serve_spa("a\x00b").path == dist / "index.html"
