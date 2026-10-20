from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.common import (  # noqa: E402
    DEFAULT_ASSETS_DIR,
    normalize_snapshot,
    snapshot_folder,
)
from app.services.convert_receita_to_parquet import dataset_from_name  # noqa: E402


DEFAULT_ZIP_DIR = DEFAULT_ASSETS_DIR / "zip"
SHARE_TOKEN = "YggdBLfdninEJX9"
WEBDAV_URL = "https://arquivos.receitafederal.gov.br/public.php/webdav"
TIMEOUT = (30, 300)
RETRIES = 5
RETRY_BACKOFF_SECONDS = 5
MAX_WORKERS = 3
CHUNK_SIZE = 1024 * 1024
DAV_NS = {"d": "DAV:"}
MANIFEST_NAME = "manifest.json"


@dataclass(frozen=True)
class ReceitaFile:
    name: str
    url: str
    size: int | None = None
    etag: str | None = None


class IncompleteDownload(Exception):
    pass


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    snapshot, files = list_receita_files(args.snapshot)
    version_dir = snapshot_folder(snapshot)
    zip_dir = DEFAULT_ZIP_DIR / version_dir

    print(f"Competencia: {snapshot}")
    print(f"Arquivos encontrados: {len(files)}")

    manifest = Manifest(zip_dir / MANIFEST_NAME, snapshot)
    zip_files = download_files(files, zip_dir, manifest)
    extracted = extract_zip_files(zip_files, DEFAULT_ASSETS_DIR, version_dir, manifest)

    print(f"Extraidos: {len(extracted)}")
    print(f"Manifesto: {manifest.path}")
    print("Download finalizado.")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Baixa e extrai os arquivos publicos de CNPJ da Receita Federal."
    )
    parser.add_argument(
        "--snapshot",
        help="Competencia no formato AAAA-MM. Padrao: a mais recente publicada.",
    )
    return parser.parse_args(argv)


class Manifest:
    """Registro do que foi baixado e extraido em uma competencia.

    Guarda tamanho e ETag informados pelo WebDAV e o SHA-256 calculado no
    download. Um ZIP so e reaproveitado quando os tres ainda conferem.
    """

    def __init__(self, path: Path, snapshot: str) -> None:
        self.path = path
        self.data: dict[str, Any] = {"snapshot": snapshot, "arquivos": {}}
        if path.exists():
            stored = json.loads(path.read_text(encoding="utf-8"))
            if stored.get("snapshot") == snapshot:
                self.data = stored

    def entry(self, name: str) -> dict[str, Any] | None:
        return self.data["arquivos"].get(name)

    def record_download(self, file: ReceitaFile, size: int, sha256: str) -> None:
        self.data["arquivos"][file.name] = {
            "tamanho": size,
            "etag": file.etag,
            "sha256": sha256,
            "baixado_em": time.strftime("%Y-%m-%d %H:%M:%S"),
            "extraidos": {},
        }
        self.save()

    def record_extraction(self, zip_name: str, member: str, dataset: str, size: int) -> None:
        entry = self.data["arquivos"].setdefault(zip_name, {"extraidos": {}})
        entry.setdefault("extraidos", {})[member] = {"dataset": dataset, "tamanho": size}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".part")
        temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.path)


def list_receita_files(snapshot: str | None = None) -> tuple[str, list[ReceitaFile]]:
    if snapshot is None:
        snapshot = discover_latest_snapshot()
    else:
        digits = normalize_snapshot(snapshot)
        snapshot = f"{digits[:4]}-{digits[4:]}"

    root = webdav_root(f"{WEBDAV_URL}/{snapshot}")
    base_url = f"https://arquivos.receitafederal.gov.br/public.php/dav/files/{SHARE_TOKEN}/{snapshot}"
    return snapshot, parse_file_listing(root, base_url)


def parse_file_listing(root: ElementTree.Element, base_url: str) -> list[ReceitaFile]:
    files: list[ReceitaFile] = []

    for response in root.findall("d:response", DAV_NS):
        href_node = response.find("d:href", DAV_NS)
        if href_node is None or not href_node.text:
            continue

        match = re.search(r"/([^/]+\.zip)$", href_node.text, re.IGNORECASE)
        if not match:
            continue

        size = response.findtext(".//d:getcontentlength", namespaces=DAV_NS)
        etag = response.findtext(".//d:getetag", namespaces=DAV_NS)
        name = match.group(1)
        files.append(
            ReceitaFile(
                name=name,
                url=f"{base_url}/{name}",
                size=int(size) if size and size.isdigit() else None,
                etag=etag.strip('"') if etag else None,
            )
        )

    return sorted(files, key=lambda file: file.name.lower())


def discover_latest_snapshot() -> str:
    root = webdav_root(WEBDAV_URL)
    snapshots: list[str] = []

    for response in root.findall("d:response", DAV_NS):
        href_node = response.find("d:href", DAV_NS)
        if href_node is None or not href_node.text:
            continue

        match = re.search(r"(\d{4}-\d{2})/?$", href_node.text)
        if match:
            snapshots.append(match.group(1))

    if not snapshots:
        raise RuntimeError("Nenhuma competencia foi encontrada no WebDAV da Receita.")

    return sorted(set(snapshots))[-1]


def webdav_root(url: str) -> ElementTree.Element:
    response = requests.request(
        "PROPFIND",
        f"{url.rstrip('/')}/",
        auth=(SHARE_TOKEN, ""),
        headers={"Depth": "1", "User-Agent": "Mozilla/5.0 CNPJ downloader"},
        timeout=60,
    )
    response.raise_for_status()
    return ElementTree.fromstring(response.content)


def download_files(files: list[ReceitaFile], zip_dir: Path, manifest: Manifest) -> list[Path]:
    zip_dir.mkdir(parents=True, exist_ok=True)
    results: list[Path] = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(download_one_file, file, zip_dir / file.name, manifest.entry(file.name)): file
            for file in files
        }

        for future in as_completed(futures):
            file = futures[future]
            try:
                target, digest = future.result()
            except Exception as exc:
                raise RuntimeError(f"Falha ao baixar {file.name}: {exc}") from exc
            if digest is not None:
                manifest.record_download(file, target.stat().st_size, digest)
            results.append(target)

    return sorted(results)


def is_current(file: ReceitaFile, target: Path, entry: dict[str, Any] | None) -> bool:
    if not target.exists() or target.stat().st_size == 0:
        return False
    if file.size is not None and target.stat().st_size != file.size:
        return False
    if entry is None:
        # ZIP baixado antes do manifesto: so o tamanho pode ser conferido.
        return file.size is not None
    if file.etag and entry.get("etag") and entry["etag"] != file.etag:
        return False
    return entry.get("tamanho") == target.stat().st_size


def download_one_file(
    file: ReceitaFile,
    target: Path,
    entry: dict[str, Any] | None = None,
) -> tuple[Path, str | None]:
    if is_current(file, target, entry):
        print(f"OK  {file.name} ja existe")
        return target, None

    temp = target.with_suffix(target.suffix + ".part")

    for attempt in range(1, RETRIES + 1):
        try:
            print(f"GET {file.name} ({attempt}/{RETRIES})")
            digest = stream_to_file(file, temp)
            temp.replace(target)
            print(f"DONE {file.name}")
            return target, digest
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status is not None and status < 500:
                raise
            if attempt == RETRIES:
                raise
            wait_before_retry(file.name, exc, attempt)
        except (requests.RequestException, IncompleteDownload) as exc:
            if attempt == RETRIES:
                raise
            wait_before_retry(file.name, exc, attempt)

    raise RuntimeError(f"Falha ao baixar {file.name}")


def stream_to_file(file: ReceitaFile, temp: Path) -> str:
    digest = hashlib.sha256()
    with requests.get(file.url, stream=True, timeout=TIMEOUT) as response:
        response.raise_for_status()
        header_size = response.headers.get("Content-Length")
        compressed = bool(response.headers.get("Content-Encoding"))
        written = 0

        with temp.open("wb") as output:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                if chunk:
                    output.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)

    expected = file.size if file.size is not None else (
        int(header_size) if header_size and not compressed else None
    )
    if expected is not None and written != expected:
        raise IncompleteDownload(f"recebidos {written} de {expected} bytes")
    return digest.hexdigest()


def wait_before_retry(name: str, exc: Exception, attempt: int) -> None:
    wait = RETRY_BACKOFF_SECONDS * 2 ** (attempt - 1)
    print(f"RETRY {name}: {exc.__class__.__name__}: {exc}; nova tentativa em {wait}s")
    time.sleep(wait)


def extract_zip_files(
    zip_files: list[Path],
    assets_dir: Path,
    version_dir: str,
    manifest: Manifest | None = None,
) -> list[Path]:
    extracted: list[Path] = []

    for zip_file in zip_files:
        print(f"ZIP {zip_file.name}")

        try:
            archive = zipfile.ZipFile(zip_file)
        except zipfile.BadZipFile as exc:
            zip_file.unlink()
            raise RuntimeError(
                f"{zip_file.name} esta corrompido e foi removido. Rode o download novamente."
            ) from exc

        with archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue

                member_name = Path(member.filename).name
                dataset = dataset_from_name(member_name) or dataset_from_name(zip_file.name)
                if not dataset:
                    raise RuntimeError(f"Dataset nao reconhecido para {member_name}.")

                target_dir = assets_dir / dataset / version_dir
                target_dir.mkdir(parents=True, exist_ok=True)
                target = target_dir / member_name

                if target.exists() and target.stat().st_size == member.file_size:
                    print(f"OK  {dataset}/{version_dir}/{member_name} ja existe")
                else:
                    print(f"OUT {dataset}/{version_dir}/{member_name}")
                    temp = target.with_name(target.name + ".part")
                    with archive.open(member) as source, temp.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    temp.replace(target)

                if manifest is not None:
                    manifest.record_extraction(zip_file.name, member_name, dataset, member.file_size)
                extracted.append(target)

        if manifest is not None:
            manifest.save()

    return extracted


if __name__ == "__main__":
    main()
