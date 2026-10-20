from __future__ import annotations

import hashlib
import json
import zipfile
from xml.etree import ElementTree

import pytest
import requests

from app.services import download_receita_files as download
from app.services.download_receita_files import (
    IncompleteDownload,
    Manifest,
    ReceitaFile,
    download_files,
    extract_zip_files,
    parse_file_listing,
)


PROPFIND = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:">
  <d:response><d:href>/public.php/webdav/2026-10/</d:href>
    <d:propstat><d:prop><d:getetag>"pasta"</d:getetag></d:prop></d:propstat></d:response>
  <d:response><d:href>/public.php/webdav/2026-10/Empresas0.zip</d:href>
    <d:propstat><d:prop>
      <d:getcontentlength>570972127</d:getcontentlength>
      <d:getetag>"51ffd6930af710720929322b11eb1027"</d:getetag>
    </d:prop></d:propstat></d:response>
</d:multistatus>"""
CONTENT = b"conteudo do zip" * 1000


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.body = body
        self.status_code = status
        self.headers = {"Content-Length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def iter_content(self, chunk_size: int):
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start : start + chunk_size]


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(download, "RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(download, "CHUNK_SIZE", 4096)


def fake_server(monkeypatch, responses):
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        result = responses[min(len(calls), len(responses)) - 1]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(download.requests, "get", fake_get)
    return calls


def receita_file(body: bytes = CONTENT, etag: str = "v1") -> ReceitaFile:
    return ReceitaFile("Empresas0.zip", "https://exemplo/Empresas0.zip", len(body), etag)


def test_listing_reads_size_and_etag():
    files = parse_file_listing(ElementTree.fromstring(PROPFIND), "https://base")
    assert files == [
        ReceitaFile(
            "Empresas0.zip",
            "https://base/Empresas0.zip",
            570972127,
            "51ffd6930af710720929322b11eb1027",
        )
    ]


def test_download_records_manifest_and_skips_when_unchanged(tmp_path, monkeypatch):
    calls = fake_server(monkeypatch, [FakeResponse(CONTENT)])
    manifest = Manifest(tmp_path / "manifest.json", "2026-10")

    download_files([receita_file()], tmp_path, manifest)
    download_files([receita_file()], tmp_path, Manifest(tmp_path / "manifest.json", "2026-10"))

    assert len(calls) == 1
    stored = json.loads((tmp_path / "manifest.json").read_text())
    entry = stored["arquivos"]["Empresas0.zip"]
    assert entry["sha256"] == hashlib.sha256(CONTENT).hexdigest()
    assert entry["etag"] == "v1"
    assert entry["tamanho"] == len(CONTENT)


def test_changed_etag_downloads_again(tmp_path, monkeypatch):
    new_content = CONTENT[::-1]
    calls = fake_server(monkeypatch, [FakeResponse(CONTENT), FakeResponse(new_content)])

    download_files([receita_file()], tmp_path, Manifest(tmp_path / "manifest.json", "2026-10"))
    download_files(
        [receita_file(new_content, etag="v2")],
        tmp_path,
        Manifest(tmp_path / "manifest.json", "2026-10"),
    )

    assert len(calls) == 2
    assert (tmp_path / "Empresas0.zip").read_bytes() == new_content


def test_network_errors_are_retried(tmp_path, monkeypatch):
    calls = fake_server(
        monkeypatch,
        [requests.ConnectionError("caiu"), requests.exceptions.ChunkedEncodingError(), FakeResponse(CONTENT)],
    )

    target, _ = download.download_one_file(receita_file(), tmp_path / "Empresas0.zip")

    assert len(calls) == 3
    assert target.read_bytes() == CONTENT
    assert not (tmp_path / "Empresas0.zip.part").exists()


def test_truncated_download_is_retried_then_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "RETRIES", 2)
    calls = fake_server(monkeypatch, [FakeResponse(CONTENT[:100])])

    with pytest.raises(IncompleteDownload):
        download.download_one_file(receita_file(), tmp_path / "Empresas0.zip")

    assert len(calls) == 2
    assert not (tmp_path / "Empresas0.zip").exists()


def test_client_errors_are_not_retried(tmp_path, monkeypatch):
    calls = fake_server(monkeypatch, [FakeResponse(b"", status=404)])

    with pytest.raises(requests.HTTPError):
        download.download_one_file(receita_file(), tmp_path / "Empresas0.zip")

    assert len(calls) == 1


def test_extraction_replaces_truncated_files_and_records_manifest(tmp_path):
    zip_path = tmp_path / "Empresas0.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("K3241.K03200Y0.D61010.EMPRECSV", "linha\n" * 100)
    truncated = tmp_path / "assets" / "empresas" / "V202610" / "K3241.K03200Y0.D61010.EMPRECSV"
    truncated.parent.mkdir(parents=True)
    truncated.write_text("lin")
    manifest = Manifest(tmp_path / "manifest.json", "2026-10")

    extract_zip_files([zip_path], tmp_path / "assets", "V202610", manifest)

    assert truncated.read_text() == "linha\n" * 100
    assert not list(truncated.parent.glob("*.part"))
    stored = json.loads((tmp_path / "manifest.json").read_text())
    assert stored["arquivos"]["Empresas0.zip"]["extraidos"] == {
        "K3241.K03200Y0.D61010.EMPRECSV": {"dataset": "empresas", "tamanho": 600}
    }
