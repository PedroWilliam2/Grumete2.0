"""Carregamento de imagens em baixa resolução para o Grumete.

Fluxo: `ImageLoader.request(url)` baixa a imagem com Requests em uma thread,
decodifica com Pillow já reduzida (JPEG usa `draft`, que decodifica em escala
menor) e guarda só a miniatura RGBA em um cache LRU na RAM. A thread principal
recolhe os resultados com `drain()` e cria as texturas do pyglet.

Nada aqui toca em OpenGL, então tudo roda com segurança fora da thread da janela.
"""

from __future__ import annotations

import base64
import io
import queue
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import unquote_to_bytes, urlparse

import requests
from PIL import Image, ImageOps
from requests.adapters import HTTPAdapter

MAX_SIDE = 480  # maior lado da miniatura guardada na RAM, em pixels
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
MAX_SOURCE_PIXELS = 60_000_000  # recusa imagens gigantes (bombas de descompressão)
CACHE_BUDGET_BYTES = 48 * 1024 * 1024  # RGBA de todas as miniaturas em cache
WORKERS = 4
TIMEOUT = (5, 15)
TOTAL_TIMEOUT = 25.0

USER_AGENT = "Mozilla/5.0 (compatible; Grumete/1.0; Simplang browser)"
ACCEPT = "image/png,image/jpeg,image/gif,image/webp,image/bmp,image/*;q=0.8,*/*;q=0.3"


class ImageError(Exception):
    """Falha ao baixar ou decodificar a imagem; a mensagem já é própria para o usuário."""


@dataclass(frozen=True, slots=True)
class LoadedImage:
    width: int
    height: int
    data: bytes  # RGBA, linhas de cima para baixo
    source_width: int
    source_height: int

    @property
    def nbytes(self) -> int:
        return len(self.data)


@dataclass(frozen=True, slots=True)
class ImageResult:
    url: str
    image: LoadedImage | None
    error: str | None = None


def _decode_data_uri(uri: str) -> bytes:
    header, _, payload = uri.partition(",")
    if not payload:
        raise ImageError("data URI vazio.")
    if len(payload) > MAX_DOWNLOAD_BYTES * 2:
        raise ImageError("Imagem grande demais.")
    try:
        if ";base64" in header.lower():
            return base64.b64decode(payload, validate=False)
        return unquote_to_bytes(payload)
    except ValueError as exc:
        raise ImageError("data URI inválido.") from exc


def make_thumbnail(data: bytes, max_side: int = MAX_SIDE) -> LoadedImage:
    """Decodifica `data` e devolve uma miniatura RGBA com no máximo `max_side` de lado."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            source_w, source_h = img.size
            if source_w * source_h > MAX_SOURCE_PIXELS:
                raise ImageError(f"Imagem grande demais ({source_w}×{source_h}).")
            if img.format == "JPEG":
                # Faz o decodificador já entregar a imagem em 1/2, 1/4 ou 1/8 do tamanho.
                img.draft("RGB", (max_side, max_side))
            img.load()
            frame = ImageOps.exif_transpose(img)  # só o primeiro quadro de GIF/WebP animado
            frame.thumbnail((max_side, max_side), Image.Resampling.BILINEAR, reducing_gap=2.0)
            rgba = frame.convert("RGBA")
            return LoadedImage(rgba.width, rgba.height, rgba.tobytes(), source_w, source_h)
    except ImageError:
        raise
    except Exception as exc:  # Pillow levanta tipos variados em arquivos corrompidos
        raise ImageError("Formato de imagem não suportado ou arquivo corrompido.") from exc


def _build_session(workers: int) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": ACCEPT})
    adapter = HTTPAdapter(pool_connections=workers, pool_maxsize=workers * 2)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.max_redirects = 10
    return session


class ImageLoader:
    """Baixa e reduz imagens em segundo plano, com cache LRU limitado em bytes."""

    def __init__(
        self,
        *,
        max_side: int = MAX_SIDE,
        workers: int = WORKERS,
        cache_bytes: int = CACHE_BUDGET_BYTES,
    ) -> None:
        self.max_side = max_side
        self.results: queue.Queue[ImageResult] = queue.Queue()
        self._cache_budget = cache_bytes
        self._cache: OrderedDict[str, LoadedImage] = OrderedDict()
        self._cache_size = 0
        self._inflight: dict[str, Future[None]] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._session = _build_session(workers)
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="grumete-img")

    # --- API pública -----------------------------------------------------

    def get_cached(self, url: str) -> LoadedImage | None:
        with self._lock:
            image = self._cache.get(url)
            if image is not None:
                self._cache.move_to_end(url)
            return image

    def request(self, url: str, referer: str | None = None) -> None:
        """Agenda o download. O resultado chega em `results` (veja `drain`)."""
        with self._lock:
            if self._closed or url in self._cache or url in self._inflight:
                return
            self._inflight[url] = self._pool.submit(self._work, url, referer)

    def drain(self) -> list[ImageResult]:
        """Recolhe, sem bloquear, todos os resultados prontos."""
        out: list[ImageResult] = []
        while True:
            try:
                out.append(self.results.get_nowait())
            except queue.Empty:
                return out

    def cancel_pending(self) -> None:
        """Cancela o que ainda não começou a baixar (ex.: ao trocar de página)."""
        with self._lock:
            for url, future in list(self._inflight.items()):
                if future.cancel():
                    del self._inflight[url]

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._session.close()

    # --- trabalho em thread ----------------------------------------------

    def _work(self, url: str, referer: str | None) -> None:
        image: LoadedImage | None = None
        error: str | None = None
        try:
            image = make_thumbnail(self._download(url, referer), self.max_side)
        except ImageError as exc:
            error = str(exc)
        except Exception as exc:
            error = f"Erro inesperado: {exc!r}"

        with self._lock:
            self._inflight.pop(url, None)
            if image is not None:
                self._store(url, image)
        self.results.put(ImageResult(url, image, error))

    def _store(self, url: str, image: LoadedImage) -> None:
        self._cache[url] = image
        self._cache_size += image.nbytes
        while self._cache_size > self._cache_budget and len(self._cache) > 1:
            _, evicted = self._cache.popitem(last=False)
            self._cache_size -= evicted.nbytes

    def _download(self, url: str, referer: str | None) -> bytes:
        if url.startswith("data:"):
            return _decode_data_uri(url)

        scheme = urlparse(url).scheme.lower()
        if scheme not in {"http", "https"}:
            raise ImageError(f"Esquema não suportado: {scheme or 'vazio'}.")

        headers = {"Referer": referer} if referer else {}
        started = time.monotonic()
        try:
            with self._session.get(url, headers=headers, timeout=TIMEOUT, stream=True) as resp:
                resp.raise_for_status()
                kind = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if kind == "image/svg+xml":
                    raise ImageError("SVG não é suportado.")
                if kind and not kind.startswith("image/") and kind != "application/octet-stream":
                    raise ImageError(f"O endereço não é uma imagem ({kind}).")

                declared = resp.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > MAX_DOWNLOAD_BYTES:
                    raise ImageError(f"Imagem grande demais ({int(declared) / 1024:.0f} KB).")

                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_content(chunk_size=32768):
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise ImageError("Imagem grande demais.")
                    if time.monotonic() - started > TOTAL_TIMEOUT:
                        raise ImageError("O download da imagem demorou demais.")
                    chunks.append(chunk)
                return b"".join(chunks)
        except ImageError:
            raise
        except requests.exceptions.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else 0
            raise ImageError(f"O servidor respondeu HTTP {code}.") from exc
        except requests.exceptions.Timeout as exc:
            raise ImageError("Tempo esgotado ao baixar a imagem.") from exc
        except requests.exceptions.RequestException as exc:
            raise ImageError("Falha de rede ao baixar a imagem.") from exc