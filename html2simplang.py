"""Conversor simples de HTML para Simplang.

Mapeamento:
    <h1>                 -> <title>
    <h2>                 -> <subtitle:1>
    <h3>                 -> <subtitle:2>
    <h4>..<h6>           -> <subtitle:3>
    <p>, <div>, ...      -> <paragrafer>
    <li>                 -> <paragrafer> com prefixo "• "
    <a href="...">       -> <link url="...">
    <input>...</input>   -> <input> (block; texto interno é o valor padrão)
    <button>...</button> -> <button> (inline; apenas visual)
    <hr>                 -> <space>
    <title> (head)       -> <title>, só se o documento não tiver <h1>

Limitações: a Simplang não tem aninhamento, então um parágrafo com link,
input ou button é dividido em nós separados. Imagens, scripts e estilos são
ignorados e a formatação inline (negrito, itálico...) é descartada.

Uso:
    python html2simplang.py entrada.html [-o saida.txt]
"""

from __future__ import annotations

import argparse
import sys
from html.parser import HTMLParser

from simplang import SPACE_NODE_TAG, Node, base_tag, serialize_document

IGNORED_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "canvas", "object"}

HEADINGS = {
    "h1": "title",
    "h2": "subtitle:1",
    "h3": "subtitle:2",
    "h4": "subtitle:3",
    "h5": "subtitle:3",
    "h6": "subtitle:3",
}

BLOCK_TAGS = {
    "p", "div", "section", "article", "aside", "header", "footer", "main", "nav",
    "ul", "ol", "li", "dl", "dt", "dd", "blockquote", "pre", "table", "tr", "td",
    "th", "figure", "figcaption", "form", "fieldset", "address", "details", "summary",
}

PARAGRAPH = "paragrafer"
LIST_PREFIX = "• "


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _Converter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[Node] = []
        self.html_title = ""
        self._kind = PARAGRAPH
        self._text: list[str] = []
        self._prefix = ""
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._link_url: str | None = None
        self._link_parts: list[str] = []
        self._control_tag: str | None = None
        self._control_parts: list[str] = []

    # --- saída -----------------------------------------------------------

    def _add_space(self) -> None:
        if self.nodes and self.nodes[-1].tag != SPACE_NODE_TAG:
            self.nodes.append(Node(tag=SPACE_NODE_TAG))

    def _emit(self, node: Node) -> None:
        if node.tag == "title" or base_tag(node.tag) == "subtitle":
            self._add_space()
        self.nodes.append(node)

    def _flush(self) -> None:
        text = _clean(self._text)
        self._text = []
        if not text:
            return
        if self._prefix:
            text = self._prefix + text
            self._prefix = ""
        self._emit(Node(tag=self._kind, text=text))

    def _open_link(self, href: str | None) -> None:
        self._close_link()
        self._close_control()
        if not href:
            return
        self._flush()
        self._link_url = href
        self._link_parts = []

    def _close_link(self) -> None:
        if self._link_url is None:
            return
        text = _clean(self._link_parts) or self._link_url
        self._emit(Node(tag="link", attrs={"url": self._link_url}, text=text, display="inline"))
        self._link_url = None
        self._link_parts = []

    def _open_control(self, tag: str) -> None:
        self._close_link()
        self._close_control()
        self._flush()
        self._control_tag = tag
        self._control_parts = []

    def _close_control(self) -> None:
        if self._control_tag is None:
            return
        text = _clean(self._control_parts)
        display = "block" if self._control_tag == "input" else "inline"
        self._emit(Node(tag=self._control_tag, text=text, display=display))
        self._control_tag = None
        self._control_parts = []

    # --- eventos do HTMLParser ------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in IGNORED_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return

        if tag == "title":
            self._in_title = True
        elif tag in HEADINGS:
            self._close_control()
            self._flush()
            self._prefix = ""
            self._kind = HEADINGS[tag]
        elif tag in BLOCK_TAGS:
            self._close_control()
            self._flush()
            self._kind = PARAGRAPH
            self._prefix = LIST_PREFIX if tag == "li" else ""
        elif tag == "br":
            if self._control_tag is not None:
                self._control_parts.append(" ")
            else:
                self._text.append(" ")
        elif tag == "hr":
            self._close_control()
            self._flush()
            self._add_space()
        elif tag == "a":
            self._open_link(dict(attrs).get("href"))
        elif tag in {"input", "button"}:
            self._open_control(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in IGNORED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return

        if tag == "title":
            self._in_title = False
            self.html_title = _clean(self._title_parts)
            self._title_parts = []
        elif tag == "a":
            self._close_link()
        elif tag == self._control_tag:
            self._close_control()
        elif tag in HEADINGS or tag in BLOCK_TAGS:
            self._close_control()
            self._flush()
            self._kind = PARAGRAPH
            self._prefix = ""

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self._title_parts.append(data)
        elif self._link_url is not None:
            self._link_parts.append(data)
        elif self._control_tag is not None:
            self._control_parts.append(data)
        else:
            self._text.append(data)

    # --- resultado -------------------------------------------------------

    def finish(self) -> list[Node]:
        self._close_link()
        self._close_control()
        self._flush()

        nodes = list(self.nodes)
        if self.html_title and not any(n.tag == "title" for n in nodes):
            nodes = [Node(tag="title", text=self.html_title), Node(tag=SPACE_NODE_TAG), *nodes]

        tidy: list[Node] = []
        for node in nodes:
            if node.tag == SPACE_NODE_TAG and (not tidy or tidy[-1].tag == SPACE_NODE_TAG):
                continue
            tidy.append(node)
        while tidy and tidy[-1].tag == SPACE_NODE_TAG:
            tidy.pop()
        return tidy


def html_to_nodes(source: str) -> list[Node]:
    parser = _Converter()
    parser.feed(source)
    parser.close()
    return parser.finish()


def html_to_simplang(source: str) -> str:
    return serialize_document(html_to_nodes(source))


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(description="Converte HTML simples em Simplang.")
    cli.add_argument("entrada", help="arquivo HTML (use - para ler da entrada padrão)")
    cli.add_argument("-o", "--saida", help="arquivo de saída (padrão: saída padrão)")
    args = cli.parse_args(argv)

    if args.entrada == "-":
        source = sys.stdin.read()
    else:
        with open(args.entrada, encoding="utf-8-sig") as handle:
            source = handle.read()

    result = html_to_simplang(source)

    if args.saida:
        with open(args.saida, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(result)
    else:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())