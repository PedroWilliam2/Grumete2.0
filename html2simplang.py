"""Conversor de HTML para Simplang usando BeautifulSoup.

Mapeamento:
    <h1>                 -> <title>
    <h2>                 -> <subtitle:1>
    <h3>                 -> <subtitle:2>
    <h4>..<h6>           -> <subtitle:3>
    <p>, <div>, ...      -> <paragrafer>
    <li>                 -> <paragrafer> com prefixo "• "
    <a href="...">       -> <link url="...">
    <img src="...">      -> <image url="..."> (texto alternativo como conteúdo; dentro de <a> ganha href)
    <form ...>           -> agrupa <input> e <button> com form_id, action e method
    <input ...>          -> <input> (block; usa value ou placeholder; ignora hidden)
    <button>...</button> -> <button> (inline; apenas visual / disparo de form)
    <hr>                 -> <space>
    <title> (head)       -> <title>, só se o documento não tiver <h1>

Uso:
    python html2simplang.py entrada.html [-o saida.txt]
"""

from __future__ import annotations

import argparse
import sys

from bs4 import BeautifulSoup, NavigableString, Tag

from simplang import SPACE_NODE_TAG, Node, base_tag, serialize_document

IGNORED_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "canvas", "object"}
HIDDEN_INPUT_TYPES = {"hidden"}
SUBMIT_INPUT_TYPES = {"submit", "button", "reset"}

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
    "th", "figure", "figcaption", "fieldset", "address", "details", "summary",
}

PARAGRAPH = "paragrafer"
LIST_PREFIX = "• "
MAX_DATA_URI = 200_000  # data: URIs maiores que isso não entram na página


def _clean(text: str) -> str:
    return " ".join(text.split())


def _attr_str(tag: Tag, name: str) -> str:
    val = tag.get(name)
    if isinstance(val, list):
        val = " ".join(str(x) for x in val)
    return _clean(str(val)) if val is not None else ""


class _SoupConverter:
    def __init__(self) -> None:
        self.nodes: list[Node] = []
        self.html_title = ""
        self._kind = PARAGRAPH
        self._buf: list[str] = []
        self._prefix = ""
        self._form_counter = 0
        self._form_stack: list[dict[str, str]] = []

    def _add_space(self) -> None:
        if self.nodes and self.nodes[-1].tag != SPACE_NODE_TAG:
            self.nodes.append(Node(tag=SPACE_NODE_TAG))

    def _emit(self, node: Node) -> None:
        if node.tag == "title" or base_tag(node.tag) == "subtitle":
            self._add_space()
        self.nodes.append(node)

    def _flush(self) -> None:
        text = _clean("".join(self._buf))
        self._buf.clear()
        if not text:
            return
        if self._prefix:
            text = self._prefix + text
            self._prefix = ""
        self._emit(Node(tag=self._kind, text=text))

    def _current_form_attrs(self) -> dict[str, str]:
        if not self._form_stack:
            return {}
        return dict(self._form_stack[-1])

    def _handle_input(self, el: Tag) -> None:
        input_type = _attr_str(el, "type").lower()
        if input_type in HIDDEN_INPUT_TYPES:
            return

        if input_type in SUBMIT_INPUT_TYPES:
            self._handle_button(el)
            return

        self._flush()
        inner = _clean(el.get_text(" ", strip=True))
        default_value = inner or _attr_str(el, "value") or _attr_str(el, "placeholder")
        attrs = self._current_form_attrs()
        name = _attr_str(el, "name")
        if name:
            attrs["name"] = name
        self._emit(Node(tag="input", attrs=attrs, text=default_value, display="block"))

    def _handle_button(self, el: Tag) -> None:
        self._flush()
        inner = _clean(el.get_text(" ", strip=True))
        label = inner or _attr_str(el, "value") or _attr_str(el, "aria-label") or "Botão"
        attrs = self._current_form_attrs()
        self._emit(Node(tag="button", attrs=attrs, text=label, display="inline"))

    def _handle_image(self, el: Tag, href: str = "") -> None:
        src = _attr_str(el, "src") or _attr_str(el, "data-src")
        if not src:
            # srcset: "url1 1x, url2 2x" -> primeira URL
            src = _attr_str(el, "srcset").split(",")[0].split(" ")[0] if el.get("srcset") else ""
        if not src or src.lower().startswith("data:image/svg"):
            return
        if len(src) > MAX_DATA_URI and src.lower().startswith("data:"):
            return

        attrs = {"url": src}
        for dim in ("width", "height"):
            value = _attr_str(el, dim)
            if value.isdigit():
                attrs[dim] = value
        # pixels de rastreamento (1x1) não valem uma requisição
        if attrs.get("width", "9").isdigit() and int(attrs.get("width", "9")) <= 2:
            return
        if attrs.get("height", "9").isdigit() and int(attrs.get("height", "9")) <= 2:
            return
        if href:
            attrs["href"] = href

        self._flush()
        self._emit(Node(tag="image", attrs=attrs, text=_attr_str(el, "alt"), display="block"))

    def _handle_link(self, el: Tag) -> None:
        href = _attr_str(el, "href")
        if not href:
            for child in el.children:
                self.walk(child)
            return

        images = el.find_all("img")
        if images:
            # Link com imagem: a imagem vira clicável e o texto (se houver) vira o link.
            for img in images:
                self._handle_image(img, href)
            text = _clean(el.get_text(" ", strip=True))
            if text:
                self._flush()
                self._emit(Node(tag="link", attrs={"url": href}, text=text, display="inline"))
            return

        self._flush()
        text = _clean(el.get_text(" ", strip=True)) or href
        self._emit(Node(tag="link", attrs={"url": href}, text=text, display="inline"))

    def walk(self, node: NavigableString | Tag) -> None:
        if isinstance(node, NavigableString):
            self._buf.append(str(node))
            return

        if not isinstance(node, Tag):
            return

        tag = (node.name or "").lower()
        if not tag or tag in IGNORED_TAGS:
            return

        if tag == "title":
            if not self.html_title:
                self.html_title = _clean(node.get_text(" ", strip=True))
            return

        if tag == "br":
            self._buf.append(" ")
            return

        if tag == "hr":
            self._flush()
            self._add_space()
            return

        if tag == "a":
            self._handle_link(node)
            return

        if tag == "img":
            self._handle_image(node)
            return

        if tag == "input":
            self._handle_input(node)
            return

        if tag == "button":
            self._handle_button(node)
            return

        if tag == "form":
            self._flush()
            self._form_counter += 1
            form_ctx = {
                "form_id": f"f{self._form_counter}",
                "action": _attr_str(node, "action"),
                "method": (_attr_str(node, "method") or "GET").upper(),
            }
            self._form_stack.append(form_ctx)
            for child in node.children:
                self.walk(child)
            self._flush()
            self._form_stack.pop()
            return

        if tag in HEADINGS:
            self._flush()
            self._prefix = ""
            self._kind = HEADINGS[tag]
            for child in node.children:
                self.walk(child)
            self._flush()
            self._kind = PARAGRAPH
            return

        if tag in BLOCK_TAGS:
            self._flush()
            prev_kind, prev_prefix = self._kind, self._prefix
            self._kind = PARAGRAPH
            self._prefix = LIST_PREFIX if tag == "li" else ""
            for child in node.children:
                self.walk(child)
            self._flush()
            self._kind, self._prefix = prev_kind, prev_prefix
            return

        for child in node.children:
            self.walk(child)

    def finish(self) -> list[Node]:
        self._flush()

        nodes = list(self.nodes)
        if self.html_title and not any(n.tag == "title" for n in nodes):
            nodes = [Node(tag="title", text=self.html_title), Node(tag=SPACE_NODE_TAG), *nodes]

        tidy: list[Node] = []
        for n in nodes:
            if n.tag == SPACE_NODE_TAG and (not tidy or tidy[-1].tag == SPACE_NODE_TAG):
                continue
            tidy.append(n)
        while tidy and tidy[-1].tag == SPACE_NODE_TAG:
            tidy.pop()
        return tidy


def html_to_nodes(source: str) -> list[Node]:
    soup = BeautifulSoup(source, "html.parser")
    converter = _SoupConverter()
    converter.walk(soup)
    return converter.finish()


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