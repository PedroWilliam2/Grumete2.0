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
    class, id, style=    -> mantidos nos nós (style só com color/background)
    <style>              -> <style> em Simplass: regras de color/background com seletores de
                            tag, .classe, #id, descendente e filho; var(), hsl(), nomes de cor
                            e degradês já resolvidos
    nome da tag, ancestrais -> `as` e `path` em cada nó, para os seletores `div p` e `.card p`
    <span class=...>     -> trecho próprio (inline) quando alguma regra pode estilizá-lo
    <body class=...>     -> atributos da <page>, para seletores como `body.dark`

Uso:
    python html2simplang.py entrada.html [-o saida.txt]
"""

from __future__ import annotations

import argparse
import re
import sys

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString  # Comment, Doctype, CData, Declaration...

from simplang import SPACE_NODE_TAG, Node, base_tag, serialize_document
from simplass import (
    PROPERTY_SPECS,
    Translated,
    format_color,
    format_declarations,
    parse_declarations,
    translate_css,
)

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

_CLASS_OK = re.compile(r"[\w-]+")  # só estes nomes cabem no atributo `path`


def _clean(text: str) -> str:
    return " ".join(text.split())


def _attr_str(tag: Tag, name: str) -> str:
    val = tag.get(name)
    if isinstance(val, list):
        val = " ".join(str(x) for x in val)
    return _clean(str(val)) if val is not None else ""


class _Frame:
    """Um elemento aberto: o que os seletores de ancestral precisam saber dele."""

    __slots__ = ("el", "tag", "classes", "ident", "inline")

    def __init__(self, el: Tag) -> None:
        self.el = el
        self.tag = (el.name or "").lower()
        self.classes = [c for c in _attr_str(el, "class").split() if _CLASS_OK.fullmatch(c)]
        ident = _attr_str(el, "id")
        self.ident = ident if _CLASS_OK.fullmatch(ident) else ""
        # estilo inline que desce aos filhos (color, background): "color:#ffffff"
        inline = parse_declarations(_attr_str(el, "style")) if el.get("style") else {}
        self.inline = ";".join(
            f"{prop}:{format_color(color)}"
            for prop, (color, _) in inline.items()
            if PROPERTY_SPECS[prop].flows_down
        )


class _SoupConverter:
    def __init__(self, css: Translated | None = None) -> None:
        self.css = css or Translated()
        self.nodes: list[Node] = []
        self.html_title = ""
        self._kind = PARAGRAPH
        # trechos de texto e, se vieram de um elemento que as regras podem estilizar, os atributos dele
        self._buf: list[tuple[str, dict[str, str] | None]] = []
        self._inline: dict[str, str] | None = None
        self._prefix = ""
        self._attrs: dict[str, str] = {}  # class/id/style do bloco que está sendo lido
        self._stack: list[_Frame] = []
        self._page_classes: list[str] = []
        self._page_id = ""
        self._page_style: dict[str, tuple] = {}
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
        segments, self._buf = self._buf, []
        if not any(attrs is not None for _, attrs in segments):
            text = _clean("".join(part for part, _ in segments))
            if not text:
                return
            if self._prefix:
                text = self._prefix + text
                self._prefix = ""
            self._emit(Node(tag=self._kind, attrs=dict(self._attrs), text=text))
            return

        # Há trechos estilizáveis (ex.: <span class="hot">): cada trecho vira um nó em linha,
        # com os atributos do próprio elemento, e o parágrafo todo flui na mesma linha.
        runs: list[tuple[dict[str, str] | None, list[str]]] = []
        for part, attrs in segments:
            if runs and runs[-1][0] is attrs:
                runs[-1][1].append(part)
            else:
                runs.append((attrs, [part]))
        pieces = [
            (attrs if attrs is not None else self._attrs, _clean("".join(parts))) for attrs, parts in runs
        ]
        first = True
        for attrs, text in pieces:
            if not text:
                continue
            if first and self._prefix:
                text = self._prefix + text
                self._prefix = ""
            node_attrs = dict(attrs)
            if first:
                node_attrs["newline"] = "1"  # começa uma linha nova, mesmo depois de um link/botão
            first = False
            self._emit(Node(tag=self._kind, attrs=node_attrs, text=text, display="inline"))

    # --- atributos de estilo -------------------------------------------------

    def _path(self, el: Tag) -> str:
        """Ancestrais que alguma regra pode usar: `div.card#main{color:#fff} ul li`."""
        css = self.css
        frames = self._stack[:-1] if self._stack and self._stack[-1].el is el else self._stack
        tokens: list[str] = []
        for frame in frames:
            relevant_classes = [c for c in frame.classes if c in css.classes]
            keep = (
                css.uses_child
                or frame.tag in css.ancestor_tags
                or (frame.tag in {"html", "body"} and "page" in css.ancestor_tags)
                or bool(relevant_classes)
                or frame.ident in css.ids
                or bool(frame.inline)
            )
            if not keep:
                continue
            token = frame.tag + "".join(f".{c}" for c in relevant_classes)
            if frame.ident and frame.ident in css.ids:
                token += f"#{frame.ident}"
            if frame.inline:
                token += "{" + frame.inline + "}"
            tokens.append(token)
        return " ".join(tokens)

    def _attrs_for(self, el: Tag) -> dict[str, str]:
        """class, id, style (só color/background) e, havendo CSS, a origem do nó no HTML."""
        attrs: dict[str, str] = {}
        for name in ("class", "id"):
            value = _attr_str(el, name)
            if value:
                attrs[name] = value
        inline = format_declarations(
            parse_declarations(_attr_str(el, "style"), variables=self.css.variables)
        )
        if inline:
            attrs["style"] = inline
        if self.css.text:
            attrs["as"] = (el.name or "").lower()
            path = self._path(el)
            if path:
                attrs["path"] = path
        return attrs

    def _inline_attrs(self, el: Tag) -> dict[str, str] | None:
        """Atributos de um elemento em linha (span, strong...) se algo puder estilizá-lo."""
        css = self.css
        tag = (el.name or "").lower()
        classes = _attr_str(el, "class").split()
        ident = _attr_str(el, "id")
        styled = bool(el.get("style")) or (
            bool(css.text)
            and (tag in css.last_tags or any(c in css.classes for c in classes) or (ident and ident in css.ids))
        )
        if not styled:
            return None
        attrs = self._attrs_for(el)
        return attrs if attrs.get("style") or css.text else None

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
        attrs.update(self._attrs_for(el))
        name = _attr_str(el, "name")
        if name:
            attrs["name"] = name
        self._emit(Node(tag="input", attrs=attrs, text=default_value, display="block"))

    def _handle_button(self, el: Tag) -> None:
        self._flush()
        inner = _clean(el.get_text(" ", strip=True))
        label = (
            inner
            or _attr_str(el, "value")
            or _attr_str(el, "aria-label")
            or _attr_str(el, "title")
        )
        if not label:
            # Botão só de ícone: dentro de um formulário que envia, vira "Enviar";
            # fora disso (depende de JavaScript) não há o que mostrar.
            if self._form_stack and _attr_str(el, "type").lower() != "button":
                label = "Enviar"
            else:
                return
        attrs = self._current_form_attrs()
        attrs.update(self._attrs_for(el))
        # Só "submit" envia o formulário; o Enter nos campos precisa saber se existe um.
        kind = _attr_str(el, "type").lower()
        attrs["type"] = kind if kind in {"submit", "button", "reset"} else "submit"
        self._emit(Node(tag="button", attrs=attrs, text=label, display="inline"))

    def _handle_image(self, el: Tag, href: str = "") -> None:
        src = _attr_str(el, "src") or _attr_str(el, "data-src")
        if not src:
            # srcset: "url1 1x, url2 2x" -> primeira URL
            src = _attr_str(el, "srcset").split(",")[0].split(" ")[0] if el.get("srcset") else ""
        if not src or src.lower().startswith("data:image/svg"):
            return
        if src.lower().split("#")[0].split("?")[0].endswith((".svg", ".svgz")):
            return  # SVG não é suportado: melhor não mostrar nada do que uma caixa de erro
        if len(src) > MAX_DATA_URI and src.lower().startswith("data:"):
            return

        attrs = {"url": src, **self._attrs_for(el)}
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
                attrs = {"url": href, **self._attrs_for(el)}
                self._emit(Node(tag="link", attrs=attrs, text=text, display="inline"))
            return

        self._flush()
        text = _clean(el.get_text(" ", strip=True)) or href
        attrs = {"url": href, **self._attrs_for(el)}
        self._emit(Node(tag="link", attrs=attrs, text=text, display="inline"))

    def walk(self, node: NavigableString | Tag) -> None:
        if not isinstance(node, Tag) or node.name == "[document]":  # a raiz do BeautifulSoup não é um elemento
            self._walk(node)
            return
        self._stack.append(_Frame(node))
        try:
            self._walk(node)
        finally:
            self._stack.pop()

    def _collect_page(self, el: Tag) -> None:
        """class/id/style de <html> e <body> valem para a página (o fundo da janela)."""
        self._page_classes += [c for c in _attr_str(el, "class").split() if c not in self._page_classes]
        self._page_id = self._page_id or _attr_str(el, "id")
        if el.get("style"):
            self._page_style.update(parse_declarations(_attr_str(el, "style"), variables=self.css.variables))

    def page_node(self) -> Node | None:
        attrs: dict[str, str] = {}
        if self._page_classes:
            attrs["class"] = " ".join(self._page_classes)
        if self._page_id:
            attrs["id"] = self._page_id
        style = format_declarations(self._page_style)
        if style:
            attrs["style"] = style
        return Node(tag="page", attrs=attrs) if attrs else None

    def _walk(self, node: NavigableString | Tag) -> None:
        if isinstance(node, NavigableString):
            if not isinstance(node, PreformattedString):  # comentários e doctype não são texto
                self._buf.append((str(node), self._inline))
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
            self._buf.append((" ", self._inline))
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
            prev_attrs = self._attrs
            self._prefix = ""
            self._kind = HEADINGS[tag]
            self._attrs = self._attrs_for(node)
            for child in node.children:
                self.walk(child)
            self._flush()
            self._kind = PARAGRAPH
            self._attrs = prev_attrs
            return

        if tag in BLOCK_TAGS:
            self._flush()
            prev_kind, prev_prefix, prev_attrs = self._kind, self._prefix, self._attrs
            self._kind = PARAGRAPH
            self._prefix = LIST_PREFIX if tag == "li" else ""
            self._attrs = self._attrs_for(node)
            for child in node.children:
                self.walk(child)
            self._flush()
            self._kind, self._prefix, self._attrs = prev_kind, prev_prefix, prev_attrs
            return

        if tag in {"html", "body"}:
            self._collect_page(node)
            for child in node.children:
                self.walk(child)
            return

        styled = self._inline_attrs(node)
        if styled is not None:
            previous, self._inline = self._inline, styled
            for child in node.children:
                self.walk(child)
            self._inline = previous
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
    css = "\n".join(
        "".join(str(part) for part in style.contents)
        for style in soup.find_all("style")
        if _attr_str(style, "media").lower() != "print"
    )
    translated = translate_css(css) if css.strip() else Translated()

    converter = _SoupConverter(translated)
    converter.walk(soup)
    nodes = converter.finish()

    head: list[Node] = []
    page = converter.page_node()
    if page is not None:
        head.append(page)
    if translated.text:
        head.append(Node(tag="style", text=translated.text))
    return head + nodes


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