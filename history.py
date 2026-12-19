"""Histórico de navegação do Grumete, salvo em JSON.

Arquivo: `~/.grumete/history.json` (a pasta pode ser trocada com a variável de ambiente
GRUMETE_HOME). Cada URL aparece uma só vez, com a última visita, o título e a contagem de
visitas; visitar de novo atualiza a entrada e a leva para o fim. O arquivo guarda no máximo
MAX_ENTRIES entradas (as mais antigas saem primeiro).

A página `grumete:history` mostra o histórico por dia; `grumete:history?clear` o apaga.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from simplang import SPACE_NODE_TAG, Node, serialize_document

MAX_ENTRIES = 500
MAX_TITLE = 120
HISTORY_URL = "grumete:history"
CLEAR_URL = "grumete:history?clear"
INTERNAL_SCHEME = "grumete"


def data_dir() -> Path:
    override = os.environ.get("GRUMETE_HOME")
    return Path(override) if override else Path.home() / ".grumete"


@dataclass
class Entry:
    url: str
    title: str
    visited: datetime  # última visita, com fuso
    visits: int = 1

    def to_json(self) -> dict[str, object]:
        return {
            "url": self.url,
            "title": self.title,
            "visited": self.visited.isoformat(timespec="seconds"),
            "visits": self.visits,
        }

    @staticmethod
    def from_json(raw: object) -> Entry | None:
        if not isinstance(raw, dict) or not isinstance(raw.get("url"), str) or not raw["url"]:
            return None
        try:
            visited = datetime.fromisoformat(str(raw.get("visited", "")))
        except ValueError:
            return None
        if visited.tzinfo is None:
            visited = visited.astimezone()
        visits = raw.get("visits")
        return Entry(
            url=raw["url"],
            title=str(raw.get("title") or ""),
            visited=visited,
            visits=visits if isinstance(visits, int) and visits > 0 else 1,
        )


class History:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "history.json"
        self.entries: list[Entry] = []  # do mais antigo para o mais recente
        self._load()

    # --- arquivo -----------------------------------------------------------

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            self._quarantine(exc)
            return
        items = raw.get("entries") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            self._quarantine(ValueError("formato desconhecido"))
            return
        parsed = [e for e in (Entry.from_json(item) for item in items) if e is not None]
        self.entries = parsed[-MAX_ENTRIES:]

    def _quarantine(self, exc: Exception) -> None:
        """Arquivo ilegível: guarda uma cópia (.bak) em vez de apagar o histórico do usuário."""
        print(f"[Grumete] histórico ilegível ({exc}); começando um novo.", file=sys.stderr)
        try:
            os.replace(self.path, self.path.with_suffix(".json.bak"))
        except OSError:
            pass

    def _save(self) -> None:
        """Grava em arquivo temporário e troca; uma queda no meio não corrompe o histórico."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".history-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({"version": 1, "entries": [e.to_json() for e in self.entries]},
                              handle, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
            except BaseException:
                os.unlink(tmp)
                raise
        except OSError as exc:  # sem permissão, disco cheio...: o navegador segue funcionando
            print(f"[Grumete] não foi possível salvar o histórico: {exc}", file=sys.stderr)

    # --- operações -----------------------------------------------------------

    def add(self, url: str, title: str = "", when: datetime | None = None) -> None:
        when = when or datetime.now().astimezone()
        title = " ".join(title.split())[:MAX_TITLE]
        visits = 1
        for i, entry in enumerate(self.entries):
            if entry.url == url:
                visits = entry.visits + 1
                title = title or entry.title
                del self.entries[i]
                break
        self.entries.append(Entry(url, title, when, visits))
        del self.entries[:-MAX_ENTRIES]
        self._save()

    def clear(self) -> None:
        self.entries.clear()
        self._save()

    # --- páginas internas ------------------------------------------------------

    def page(self, url: str, today: date | None = None) -> tuple[str, str] | None:
        """Simplang de uma página `grumete:...`, como (url final, markup); None se não existe."""
        parsed = urlparse(url)
        if parsed.scheme.lower() != INTERNAL_SCHEME or parsed.path.lower() != "history":
            return None
        if parsed.query.lower() == "clear":
            self.clear()
        return HISTORY_URL, self.render(today)

    def render(self, today: date | None = None) -> str:
        today = today or datetime.now().astimezone().date()
        nodes = [Node(tag="title", text="Histórico")]

        if not self.entries:
            nodes.append(Node(tag="paragrafer", text="Nenhuma página visitada ainda."))
            return serialize_document(nodes)

        nodes.append(Node(tag="paragrafer", text=f"{len(self.entries)} página(s). Mais recentes primeiro."))
        nodes.append(Node(tag="link", attrs={"url": CLEAR_URL}, text="Limpar histórico"))

        current_day: date | None = None
        for entry in reversed(self.entries):
            day = entry.visited.astimezone().date()
            if day != current_day:
                current_day = day
                nodes.append(Node(tag=SPACE_NODE_TAG))
                nodes.append(Node(tag="subtitle:2", text=_day_label(day, today)))
            host = urlparse(entry.url).netloc or entry.url
            where = f"{entry.title} — {host}" if entry.title else entry.url.split("://", 1)[-1].rstrip("/")
            extra = f" · {entry.visits}×" if entry.visits > 1 else ""
            text = f"{entry.visited.astimezone():%H:%M}  {where}{extra}"
            nodes.append(Node(tag="link", attrs={"url": entry.url}, text=text, display="block"))
        return serialize_document(nodes)


def _day_label(day: date, today: date) -> str:
    if day == today:
        return "Hoje"
    if day == today - timedelta(days=1):
        return "Ontem"
    return f"{day:%d/%m/%Y}"