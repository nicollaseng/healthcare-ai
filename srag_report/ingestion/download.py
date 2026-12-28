"""Download dos arquivos oficiais, com verificação de tamanho e SHA-256."""

from __future__ import annotations

import hashlib
import http.client
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .manifest import SourceFile

CHUNK = 1024 * 1024
USER_AGENT = "srag-report-poc/0.1"


class IntegrityError(RuntimeError):
    """O arquivo está incompleto ou não corresponde ao manifesto."""


def sha256_of(path: Path) -> str:
    """SHA-256 de um arquivo, lido em blocos."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: Path, source: SourceFile) -> str:
    """Confere tamanho e hash; devolve o SHA-256 ou levanta ``IntegrityError``."""
    if not path.exists():
        raise IntegrityError(f"{source.filename}: arquivo ausente; execute o comando download")
    size = path.stat().st_size
    if size != source.bytes:
        raise IntegrityError(f"{path.name}: incompleto, {size} de {source.bytes} bytes")
    digest = sha256_of(path)
    if source.sha256 and digest != source.sha256:
        raise IntegrityError(f"{path.name}: SHA-256 diferente do manifesto")
    return digest


def _fetch(request: urllib.request.Request, partial: Path) -> None:
    with urllib.request.urlopen(request, timeout=60) as response, partial.open("ab" if response.status == 206 else "wb") as output:
        while chunk := response.read(CHUNK):
            output.write(chunk)


def download(source: SourceFile, raw_dir: Path, log: Callable[[str], None] = print) -> Path:
    """Baixa um arquivo, retomando o parcial. Só o arquivo íntegro recebe o nome final."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(raw_dir, 0o700)
    target = raw_dir / source.filename
    if target.exists():
        try:
            verify(target, source)
        except IntegrityError as error:
            raise IntegrityError(f"{error}. Apague o arquivo e repita o comando download") from None
        log(f"{target.name}: já presente e íntegro")
        return target

    partial = target.with_name(target.name + ".part")
    offset = partial.stat().st_size if partial.exists() else 0
    if offset < source.bytes:
        headers = {"User-Agent": USER_AGENT}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        log(f"{target.name}: baixando {source.bytes / 1e6:.0f} MB")
        request = urllib.request.Request(source.url, headers=headers)
        try:
            _fetch(request, partial)
        except (OSError, http.client.HTTPException) as error:  # inclui TLS cortado e disco cheio
            raise IntegrityError(
                f"{source.filename}: download interrompido ({type(error).__name__}). Confira a rede e o espaço em disco"
                " e repita o comando para continuar de onde parou"
            ) from None
    try:
        verify(partial, source)
    except IntegrityError as error:
        if partial.stat().st_size >= source.bytes:
            partial.unlink()  # completo, mas corrompido: não há o que retomar
        raise IntegrityError(f"{error}. Repita o comando download") from None
    partial.replace(target)
    log(f"{target.name}: concluído e íntegro")
    return target
