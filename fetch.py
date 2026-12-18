"""Busca de páginas e envio de formulários por HTTP para o Grumete.

`fetch_page(url)` e `submit_form(...)` fazem a requisição e devolvem o resultado
já convertido para Simplang (`FetchResult`). Qualquer falha vira `FetchError`,
cuja mensagem (em português) já é própria para mostrar ao usuário.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

from html2simplang import html_to_simplang
from simplang import Node, serialize_document

USER_AGENT = (
    "Mozilla/5.0 (compatible; Grumete/1.0; Simplang browser) "
    f"python-requests/{requests.__version__}"
)

DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    # Só anunciamos o que o requests sempre sabe decodificar.
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "DNT": "1",
}

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 15
TIMEOUT = (CONNECT_TIMEOUT, READ_TIMEOUT)
TOTAL_TIMEOUT = 30.0
MAX_BYTES = 1024 * 1024
MAX_REDIRECTS = 10

HTML_TYPES = {"text/html", "application/xhtml+xml"}
ALLOWED_EXACT_TYPES = HTML_TYPES | {"application/json", "application/xml"}

HTTP_HINTS = {
    400: "requisição inválida",
    401: "o site exige autenticação",
    403: "acesso negado pelo servidor",
    404: "página não encontrada",
    405: "método não permitido",
    408: "o servidor esgotou o tempo da requisição",
    410: "a página não existe mais",
    429: "muitas requisições, tente novamente mais tarde",
    500: "erro interno do servidor",
    502: "gateway inválido",
    503: "serviço indisponível",
    504: "o gateway demorou demais para responder",
}

_DNS_MARKERS = (
    "name or service not known",
    "getaddrinfo failed",
    "nodename nor servname",
    "temporary failure in name resolution",
    "failed to resolve",
    "no address associated",
)
_REFUSED_MARKERS = ("connection refused", "actively refused", "errno 111", "winerror 10061")
_TIMEOUT_MARKERS = ("timed out", "timeout")
_UNREACHABLE_MARKERS = ("network is unreachable", "no route to host")


class FetchError(Exception):
    """Falha ao buscar a página ou enviar formulário, com mensagem pronta para o usuário."""


@dataclass
class FetchResult:
    url: str  # URL final, depois dos redirecionamentos
    status: int
    markup: str  # Simplang pronto para `parse_document`
    size: int  # bytes recebidos (já descomprimidos)
    elapsed: float  # segundos
    content_type: str


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    session.max_redirects = MAX_REDIRECTS
    return session


def normalize_url(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        raise FetchError("Digite uma URL.")

    if "://" not in raw:
        # "javascript:...", "mailto:..." etc. têm esquema próprio; "localhost:8000" não.
        other_scheme = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):(?!\d+(?:[/?#]|$))", raw)
        if other_scheme:
            raise FetchError(f"Esquema não suportado: {other_scheme.group(1)}. Use http ou https.")
        local = re.match(r"^(localhost|127\.|\[::1\])", raw, re.IGNORECASE)
        raw = ("http://" if local else "https://") + raw

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise FetchError(f"Esquema não suportado: {parsed.scheme}. Use http ou https.")
    if not parsed.hostname:
        raise FetchError("URL inválida: falta o endereço do servidor.")
    try:
        parsed.port
    except ValueError:
        raise FetchError("URL inválida: porta incorreta.") from None
    return raw


def _describe_connection_error(exc: Exception, host: str) -> str:
    text = str(exc).lower()
    if any(marker in text for marker in _DNS_MARKERS):
        return f"Não foi possível encontrar o servidor {host} (falha de DNS). Confira o endereço."
    if any(marker in text for marker in _REFUSED_MARKERS):
        return f"Conexão recusada por {host}. O servidor está desligado ou a porta está errada."
    if any(marker in text for marker in _UNREACHABLE_MARKERS):
        return f"Rede inacessível ao tentar chegar em {host}. Verifique sua conexão."
    if any(marker in text for marker in _TIMEOUT_MARKERS):
        return f"O servidor {host} demorou demais para responder."
    return f"Falha de conexão com {host}."


def _check_content_type(content_type: str) -> None:
    main = content_type.split(";")[0].strip().lower()
    if not main:
        return  # sem cabeçalho: decidimos pelo conteúdo
    if main.startswith("text/") or main in ALLOWED_EXACT_TYPES or main.endswith("+xml"):
        return
    raise FetchError(f"Tipo de conteúdo não suportado: {main}")


def _read_body(resp: requests.Response, started: float, max_bytes: int, total_timeout: float) -> bytes:
    declared = resp.headers.get("Content-Length", "")
    limit_text = f"{max_bytes / (1024 * 1024):g} MB"
    if declared.isdigit() and int(declared) > max_bytes:
        raise FetchError(f"Página grande demais ({int(declared) / 1024:.0f} KB). Limite: {limit_text}.")

    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=16384):
        total += len(chunk)
        if total > max_bytes:
            raise FetchError(f"Página grande demais. Limite: {limit_text}.")
        if time.monotonic() - started > total_timeout:
            raise FetchError(f"O download passou de {total_timeout:g} segundos e foi cancelado.")
        chunks.append(chunk)
    return b"".join(chunks)


def _decode(data: bytes, content_type: str) -> str:
    candidates: list[str] = []

    declared = re.search(r"charset=\s*[\"']?([\w.:-]+)", content_type, re.IGNORECASE)
    if declared:
        candidates.append(declared.group(1))
    else:
        sniffed = re.search(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", data[:2048], re.IGNORECASE)
        if sniffed:
            candidates.append(sniffed.group(1).decode("ascii", errors="ignore"))
    candidates.append("utf-8")

    for name in candidates:
        if name.lower().replace("_", "-") in {"utf-8", "utf8"}:
            name = "utf-8-sig"  # descarta BOM
        try:
            return data.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("cp1252", errors="replace")


def _plain_text_to_markup(text: str) -> str:
    paragraphs = (" ".join(chunk.split()) for chunk in re.split(r"\n\s*\n", text))
    nodes = [Node(tag="paragrafer", text=p) for p in paragraphs if p]
    return serialize_document(nodes)


def build_markup(text: str, content_type: str) -> str:
    """Devolve Simplang a partir do corpo da resposta (Simplang, HTML ou texto)."""
    main = content_type.split(";")[0].strip().lower()
    head = text.lstrip()[:256].lower()

    if re.match(r"<page[\s>]", head):
        return text
    if main in HTML_TYPES or head.startswith(("<!doctype html", "<html")):
        return html_to_simplang(text)
    return _plain_text_to_markup(text)


def _execute_request(
    raw_url: str,
    *,
    method: str = "GET",
    payload: dict[str, str] | None = None,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = TIMEOUT,
    total_timeout: float = TOTAL_TIMEOUT,
    max_bytes: int = MAX_BYTES,
) -> FetchResult:
    url = normalize_url(raw_url)
    host = urlparse(url).hostname or url
    session = session or build_session()
    verb = (method or "GET").upper()
    started = time.monotonic()

    try:
        req_kwargs: dict[str, object] = {"timeout": timeout, "stream": True}
        if payload:
            if verb == "POST":
                req_kwargs["data"] = payload
            else:
                req_kwargs["params"] = payload

        with session.request(verb, url, **req_kwargs) as resp:
            resp.raise_for_status()
            content_type = resp.headers.get("Content-Type", "")
            _check_content_type(content_type)
            data = _read_body(resp, started, max_bytes, total_timeout)
            final_url, status = resp.url, resp.status_code
    except FetchError:
        raise
    except requests.exceptions.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else 0
        reason = exc.response.reason if exc.response is not None else ""
        hint = HTTP_HINTS.get(code)
        if hint is None and code >= 500:
            hint = "erro no servidor"
        detail = f" ({hint})" if hint else ""
        raise FetchError(f"O servidor respondeu HTTP {code} {reason}".strip() + detail + ".") from exc
    except requests.exceptions.SSLError as exc:
        raise FetchError(
            f"Falha na verificação do certificado seguro (SSL/TLS) de {host}. "
            "O site pode estar mal configurado ou a conexão pode estar sendo interceptada."
        ) from exc
    except requests.exceptions.ConnectTimeout as exc:
        raise FetchError(f"Tempo esgotado ao conectar com {host}.") from exc
    except requests.exceptions.Timeout as exc:
        raise FetchError(f"O servidor {host} demorou demais para responder.") from exc
    except requests.exceptions.TooManyRedirects as exc:
        raise FetchError(f"Redirecionamentos demais (limite: {MAX_REDIRECTS}).") from exc
    except requests.exceptions.ConnectionError as exc:
        raise FetchError(_describe_connection_error(exc, host)) from exc
    except (
        requests.exceptions.InvalidURL,
        requests.exceptions.MissingSchema,
        requests.exceptions.InvalidSchema,
    ) as exc:
        raise FetchError(f"URL inválida: {exc}") from exc
    except (
        requests.exceptions.ContentDecodingError,
        requests.exceptions.ChunkedEncodingError,
    ) as exc:
        raise FetchError("A resposta do servidor veio corrompida ou incompleta.") from exc
    except requests.exceptions.RequestException as exc:
        raise FetchError(f"Falha na requisição: {exc}") from exc

    text = _decode(data, content_type)
    return FetchResult(
        url=final_url,
        status=status,
        markup=build_markup(text, content_type),
        size=len(data),
        elapsed=time.monotonic() - started,
        content_type=content_type,
    )


def fetch_page(
    raw_url: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = TIMEOUT,
    total_timeout: float = TOTAL_TIMEOUT,
    max_bytes: int = MAX_BYTES,
) -> FetchResult:
    return _execute_request(
        raw_url,
        method="GET",
        payload=None,
        session=session,
        timeout=timeout,
        total_timeout=total_timeout,
        max_bytes=max_bytes,
    )


def submit_form(
    raw_url: str,
    *,
    method: str = "GET",
    payload: dict[str, str] | None = None,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = TIMEOUT,
    total_timeout: float = TOTAL_TIMEOUT,
    max_bytes: int = MAX_BYTES,
) -> FetchResult:
    return _execute_request(
        raw_url,
        method=method,
        payload=payload or {},
        session=session,
        timeout=timeout,
        total_timeout=total_timeout,
        max_bytes=max_bytes,
    )