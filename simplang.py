"""Núcleo da Simplang: modelo de nós, parser, serialização e estilos."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

TOKEN_RE = re.compile(r"<(/?)([a-zA-Z0-9_:]+)([^>]*)>|([^<]+)", re.DOTALL)
ATTR_RE = re.compile(
    r'([a-zA-Z0-9_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))'
)

SPACE_TAGS = {"space", "espace"}
SPACE_NODE_TAG = "espace"
DISPLAYS = {"block", "inline"}
EMPTY_OK_TAGS = {"input", "button", "image"}  # valem mesmo sem texto

TEXT_COLOR = (17, 24, 39, 255)
HEADING_COLOR = (31, 41, 55, 255)
LINK_COLOR = (29, 78, 216, 255)
INPUT_TEXT_COLOR = (55, 65, 81, 255)
BUTTON_TEXT_COLOR = (255, 255, 255, 255)
IMAGE_TEXT_COLOR = (107, 114, 128, 255)
SUBTITLE_SIZES = {1: 18, 2: 15, 3: 13}


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    text: str = ""
    display: str = "block"


@dataclass(frozen=True)
class Style:
    font_size: int
    bold: bool = False
    color: tuple[int, int, int, int] = TEXT_COLOR
    underline: bool = False


def base_tag(tag: str) -> str:
    """'subtitle:2' -> 'subtitle'."""
    return tag.split(":", 1)[0]


def default_display(tag: str) -> str:
    if tag in {"link", "button"}:
        return "inline"
    return "block"


def parse_attrs(raw: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in ATTR_RE.finditer(raw):
        key = match.group(1).lower()
        value = next((g for g in match.groups()[1:] if g is not None), "")
        attrs[key] = html.unescape(value)
    return attrs


def parse_document(source: str) -> list[Node]:
    """Converte texto Simplang em uma lista plana de nós.

    - `<space>` não tem tag de fechamento.
    - O fechamento é tolerante: `</subtitle>` fecha `<subtitle:1>`.
    - Uma tag aberta sem fechamento é encerrada quando outra tag começa.
    - Entidades (&lt; &gt; &amp; ...) são decodificadas no texto e nos atributos.
    - `<style>...</style>` (veja simplass.py) vira um nó de tag "style" com o texto bruto;
      quem renderiza o remove da lista com `simplass.apply_styles`.
    """
    nodes: list[Node] = []
    current: Node | None = None

    def commit() -> None:
        nonlocal current
        if current is not None:
            if current.tag == "style":
                text = html.unescape(current.text).strip()  # CSS precisa das quebras de linha
            else:
                text = " ".join(html.unescape(current.text).split())
            if text or current.tag in EMPTY_OK_TAGS:
                current.text = text
                nodes.append(current)
            current = None

    for match in TOKEN_RE.finditer(source):
        closing, tag_name, raw_attrs, text_chunk = match.groups()

        if text_chunk is not None:
            if current is not None:
                current.text += text_chunk
            continue

        tag = tag_name.lower()

        if tag == "page":
            commit()
            if not closing:
                page_attrs = parse_attrs(raw_attrs or "")
                if page_attrs:  # class/id/style da página: viram um nó "page" (veja simplass)
                    nodes.append(Node(tag="page", attrs=page_attrs))
            continue

        if tag in SPACE_TAGS:
            if not closing:
                commit()
                nodes.append(Node(tag=SPACE_NODE_TAG))
            continue

        if closing:
            if current is not None and base_tag(current.tag) == base_tag(tag):
                commit()
            continue

        commit()
        attrs = parse_attrs(raw_attrs or "")
        display = attrs.get("display", default_display(tag)).lower()
        if display not in DISPLAYS:
            display = default_display(tag)
        current = Node(tag=tag, attrs=attrs, display=display)

    commit()
    return nodes


def serialize_node(node: Node) -> str:
    if node.tag == SPACE_NODE_TAG:
        return "<space>"
    out_attrs = dict(node.attrs)
    if node.display in DISPLAYS and node.display != default_display(node.tag):
        out_attrs["display"] = node.display
    attrs = "".join(
        f' {key}="{html.escape(value, quote=True)}"' for key, value in out_attrs.items()
    )
    text = html.escape(node.text, quote=False)
    return f"<{node.tag}{attrs}>\n    {text}\n</{node.tag}>"


def serialize_document(nodes: list[Node]) -> str:
    body = list(nodes)
    page_attrs = ""
    if body and body[0].tag == "page":
        page_attrs = "".join(
            f' {key}="{html.escape(value, quote=True)}"' for key, value in body.pop(0).attrs.items()
        )
    parts = [f"<page{page_attrs}>", *(serialize_node(node) for node in body), "</page>"]
    return "\n\n".join(parts) + "\n"


def style_for(node: Node) -> Style:
    if node.tag == "title":
        return Style(22, bold=True)

    if base_tag(node.tag) == "subtitle":
        _, _, level_str = node.tag.partition(":")
        level = int(level_str) if level_str.isdigit() else 1
        level = min(max(level, 1), 3)
        return Style(SUBTITLE_SIZES[level], bold=True, color=HEADING_COLOR)

    if node.tag == "link":
        return Style(12, color=LINK_COLOR, underline=True)

    if node.tag == "input":
        return Style(12, color=INPUT_TEXT_COLOR)

    if node.tag == "button":
        return Style(12, bold=True, color=BUTTON_TEXT_COLOR)

    if node.tag == "image":
        return Style(11, color=IMAGE_TEXT_COLOR)  # usado no texto alternativo

    return Style(12)