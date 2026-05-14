from __future__ import annotations

import re
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

import requests

try:
    from .convert_receita_to_parquet import DEFAULT_ASSETS_DIR, dataset_from_name, snapshot_folder
except ImportError:
    from convert_receita_to_parquet import DEFAULT_ASSETS_DIR, dataset_from_name, snapshot_folder


DEFAULT_ZIP_DIR = DEFAULT_ASSETS_DIR / "zip"
SHARE_TOKEN = "YggdBLfdninEJX9"
WEBDAV_URL = "https://arquivos.receitafederal.gov.br/public.php/webdav"
TIMEOUT = (30, 300)
RETRIES = 3
MAX_WORKERS = 3
DAV_NS = {"d": "DAV:"}


@dataclass(frozen=True)
class ReceitaFile:
    name: str
    url: str


def main() -> None:
    snapshot, files = list_receita_files()
    version_dir = snapshot_folder(snapshot)
    zip_dir = DEFAULT_ZIP_DIR / version_dir

    print(f"Competencia: {snapshot}")
    print(f"Arquivos encontrados: {len(files)}")

    zip_files = download_files(files, zip_dir)
    extracted = extract_zip_files(zip_files, DEFAULT_ASSETS_DIR, version_dir)

    print(f"Extraidos: {len(extracted)}")
    print("Download finalizado.")


def list_receita_files() -> tuple[str, list[ReceitaFile]]:
    snapshot = discover_latest_snapshot()
    root = webdav_root(f"{WEBDAV_URL}/{snapshot}")
    base_url = f"https://arquivos.receitafederal.gov.br/public.php/dav/files/{SHARE_TOKEN}/{snapshot}"
    files: list[ReceitaFile] = []

    for response in root.findall("d:response", DAV_NS):
        href_node = response.find("d:href", DAV_NS)
        if href_node is None or not href_node.text:
            continue

        match = re.search(r"/([^/]+\.zip)$", href_node.text, re.IGNORECASE)
        if match:
            name = match.group(1)
            files.append(ReceitaFile(name=name, url=f"{base_url}/{name}"))

    return snapshot, sorted(files, key=lambda file: file.name.lower())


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


def download_files(files: list[ReceitaFile], zip_dir: Path) -> list[Path]:
    zip_dir.mkdir(parents=True, exist_ok=True)
    results: list[Path] = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(download_one_file, file, zip_dir / file.name): file
            for file in files
        }

        for future in as_completed(futures):
            file = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:
                raise RuntimeError(f"Falha ao baixar {file.name}: {exc}") from exc

    return sorted(results)


def download_one_file(file: ReceitaFile, target: Path) -> Path:
    if target.exists() and target.stat().st_size > 0:
        print(f"OK  {file.name} ja existe")
        return target

    temp = target.with_suffix(target.suffix + ".part")

    for attempt in range(1, RETRIES + 1):
        try:
            print(f"GET {file.name} ({attempt}/{RETRIES})")
            with requests.get(file.url, stream=True, timeout=TIMEOUT) as response:
                response.raise_for_status()
                with temp.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            output.write(chunk)

            temp.replace(target)
            print(f"DONE {file.name}")
            return target
        except requests.exceptions.Timeout:
            if attempt == RETRIES:
                raise
            print(f"TIMEOUT {file.name}; tentando novamente")

    return target


def extract_zip_files(zip_files: list[Path], assets_dir: Path, version_dir: str) -> list[Path]:
    extracted: list[Path] = []

    for zip_file in zip_files:
        print(f"ZIP {zip_file.name}")

        with zipfile.ZipFile(zip_file) as archive:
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

                if target.exists() and target.stat().st_size > 0:
                    print(f"OK  {dataset}/{version_dir}/{member_name} ja existe")
                    extracted.append(target)
                    continue

                print(f"OUT {dataset}/{version_dir}/{member_name}")
                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)

                extracted.append(target)

    return extracted


if __name__ == "__main__":
    main()
