"""Grumete: navegador de páginas Simplang feito com pyglet.

Uso:
    python main.py                 # abre a página de exemplo
    python main.py pagina.txt      # abre um arquivo Simplang
    python main.py pagina.html     # converte o HTML para Simplang e abre

Na janela, digite uma URL na barra de endereço e pressione Enter ou clique em "Ir".

Imagens (<image url=...>) são baixadas em segundo plano por `images.py` e mantidas
na RAM como miniaturas de baixa resolução.
"""

from __future__ import annotations

import argparse
import queue
import sys
import threading
import webbrowser
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlparse

import pyglet
from pyglet.graphics import Group
from pyglet.gui import TextEntry
from pyglet.math import Mat4, Vec3
from pyglet.window import key, mouse

from fetch import FetchError, FetchResult, build_session, fetch_page, submit_form
from html2simplang import html_to_simplang
from images import ImageLoader, LoadedImage
from simplang import SPACE_NODE_TAG, Node, Style, parse_document, style_for

MARGIN = 6
PADDING = 12
SPACE_HEIGHT = 6
CONTROL_PAD_X = 12
CONTROL_PAD_Y = 7
INPUT_MAX_WIDTH = 360
INPUT_HEIGHT = 30
BUTTON_MIN_WIDTH = 64.0
BUTTON_HEIGHT = 28.0
VIEWPORT_WIDTH = 760
VIEWPORT_HEIGHT = 520
MIN_WIDTH = 360
MIN_HEIGHT = 200
SCROLL_STEP = 28.0
RESIZE_DEBOUNCE = 0.08  # segundos sem redimensionar antes de refazer o layout
BACKGROUND = (1.0, 1.0, 1.0, 1.0)

IMAGE_PLACEHOLDER_SIZE = (200.0, 120.0)
IMAGE_MAX_PLACEHOLDER_HEIGHT = 600.0
IMAGE_PLACEHOLDER_BG = (243, 244, 246)
IMAGE_PLACEHOLDER_BORDER = (209, 213, 219)

TOOLBAR_HEIGHT = 44
STATUS_HEIGHT = 24
BUTTON_WIDTH = 56
FIELD_PAD = 3

TOOLBAR_BG = (243, 244, 246)
TOOLBAR_BORDER = (209, 213, 219)
FIELD_BORDER = (156, 163, 175)
INPUT_BG = (249, 250, 251)
INPUT_BORDER = (156, 163, 175)
BTN_VISUAL_BG = (29, 78, 216)
BTN_VISUAL_BORDER = (30, 64, 175)
BUTTON_COLOR = (29, 78, 216)
BUTTON_HOVER = (30, 64, 175)
BUTTON_BUSY = (107, 114, 128)
WHITE = (255, 255, 255, 255)

# tipo de mensagem -> (cor de fundo, cor do texto)
STATUS_STYLES = {
    "info": ((243, 244, 246), (55, 65, 81, 255)),
    "loading": ((219, 234, 254), (30, 64, 175, 255)),
    "ok": ((220, 252, 231), (22, 101, 52, 255)),
    "error": ((185, 28, 28), (255, 255, 255, 255)),
}

SAFE_URL_SCHEMES = {"mailto"}  # esquemas entregues ao sistema; http/https abrem no Grumete
HTML_SUFFIXES = {".html", ".htm"}
CLICKABLE_TAGS = {"link", "image"}  # só reagem ao clique se tiverem URL

_MISSING = object()


class ScrollGroup(Group):
    """Aplica a rolagem como translação de view: rolar é O(1), sem mexer em cada item."""

    def __init__(self, window: PygletBrowser) -> None:
        super().__init__(order=0)
        self.window = window

    def set_state(self) -> None:
        self.window.view = Mat4.from_translation(Vec3(0.0, self.window.scroll_y, 0.0))

    def unset_state(self) -> None:
        self.window.view = Mat4()


@dataclass
class RenderItem:
    node: Node
    left: float
    top: float
    width: float
    height: float
    label: pyglet.text.Label | None = None
    url: str | None = None
    underline_line: pyglet.shapes.Line | None = None
    box_border: pyglet.shapes.Rectangle | None = None
    box_rect: pyglet.shapes.Rectangle | None = None
    sprite: pyglet.sprite.Sprite | None = None

    def contains(self, doc_x: float, doc_y: float) -> bool:
        return (
            self.left <= doc_x <= self.left + self.width
            and self.top <= doc_y <= self.top + self.height
        )

    def delete(self) -> None:
        """Libera os objetos gráficos já, sem esperar o coletor de lixo."""
        for obj in (self.label, self.underline_line, self.box_border, self.box_rect, self.sprite):
            if obj is not None:
                obj.delete()
        self.label = self.underline_line = self.box_border = self.box_rect = self.sprite = None


@dataclass
class Cursor:
    """Posição de layout, em coordenadas de documento (y cresce para baixo)."""

    x: float = float(PADDING)
    y: float = float(PADDING)
    row_bottom: float = float(PADDING)
    in_inline_run: bool = False

    def break_row(self) -> None:
        self.y = self.row_bottom + MARGIN
        self.x = float(PADDING)

    def end_inline_run(self) -> None:
        if self.in_inline_run:
            self.break_row()
            self.in_inline_run = False


def open_url(url: str) -> bool:
    """Entrega ao sistema uma URL de esquema seguro (ex.: mailto:)."""
    if urlparse(url).scheme.lower() not in SAFE_URL_SCHEMES:
        return False
    webbrowser.open(url)
    return True


def in_box(x: float, y: float, box: tuple[float, float, float, float]) -> bool:
    left, bottom, right, top = box
    return left <= x <= right and bottom <= y <= top


@lru_cache(maxsize=4096)
def measure_text(text: str, font_size: int, bold: bool) -> tuple[float, float]:
    """Largura e altura de uma linha de texto. O cache evita recriar rótulos a cada layout."""
    probe = pyglet.text.Label(text, font_size=font_size, weight="bold" if bold else "normal")
    size = (float(probe.content_width), float(probe.content_height))
    probe.delete()
    return size


def measure(text: str, style: Style) -> tuple[float, float]:
    return measure_text(text, style.font_size, style.bold)


def make_label(
    text: str,
    style: Style,
    *,
    x: float = 0,
    y: float = 0,
    width: int | None = None,
    multiline: bool = False,
    align: str = "left",
    anchor_x: str = "left",
    anchor_y: str = "top",
    batch: pyglet.graphics.Batch | None = None,
    group: Group | None = None,
) -> pyglet.text.Label:
    return pyglet.text.Label(
        text,
        font_size=style.font_size,
        weight="bold" if style.bold else "normal",
        color=style.color,
        x=x,
        y=y,
        width=width,
        multiline=multiline,
        align=align,
        anchor_x=anchor_x,
        anchor_y=anchor_y,
        batch=batch,
        group=group,
    )


class PygletBrowser(pyglet.window.Window):
    _ready = False

    def __init__(self, markup: str) -> None:
        super().__init__(
            width=VIEWPORT_WIDTH,
            height=VIEWPORT_HEIGHT,
            caption="Grumete",
            resizable=True,
        )
        self.set_minimum_size(MIN_WIDTH, MIN_HEIGHT)
        pyglet.gl.glClearColor(*BACKGROUND)

        self.nodes = parse_document(markup)
        self.batch = pyglet.graphics.Batch()
        self.scroll_y = 0.0  # precisa existir antes do primeiro desenho (ScrollGroup)
        self.scroll_group = ScrollGroup(self)
        self.doc_border_group = Group(order=0, parent=self.scroll_group)
        self.doc_bg_group = Group(order=1, parent=self.scroll_group)
        self.doc_fg_group = Group(order=2, parent=self.scroll_group)
        self.items: list[RenderItem] = []
        self.focused_input: RenderItem | None = None
        self.content_height = float(VIEWPORT_HEIGHT)
        self.current_url = ""

        self.session = build_session()
        self.loader = ImageLoader()
        # url -> LoadedImage (pronta) | str (mensagem de erro) | None (baixando)
        self._image_state: dict[str, object] = {}
        self._textures: dict[str, pyglet.image.Texture] = {}

        self._loading = False
        self._hover_button = False
        self._status_text = ""
        self._button_box = (0.0, 0.0, 0.0, 0.0)
        self._results: queue.Queue[tuple[str, object]] = queue.Queue()

        self.hand_cursor = self.get_system_mouse_cursor(self.CURSOR_HAND)
        self.default_cursor = self.get_system_mouse_cursor(self.CURSOR_DEFAULT)
        self.text_cursor = self.get_system_mouse_cursor(self.CURSOR_TEXT)
        self._current_cursor = None

        self._build_chrome()
        self._ready = True
        self._layout_chrome()
        self._set_status("Pronto. Digite uma URL e pressione Enter ou clique em Ir.", "info")
        self.rebuild_layout()
        pyglet.clock.schedule_interval(self._poll_results, 0.1)

    # --- barra de endereço e barra de status ------------------------------

    def _build_chrome(self) -> None:
        self.ui_batch = pyglet.graphics.Batch()
        bars = Group(order=0)
        border = Group(order=1)
        field_bg = Group(order=2)
        field = Group(order=3)
        button = Group(order=4)
        text = Group(order=5)

        shapes = pyglet.shapes
        self.toolbar_bg = shapes.Rectangle(0, 0, 1, 1, color=TOOLBAR_BG, batch=self.ui_batch, group=bars)
        self.toolbar_line = shapes.Rectangle(0, 0, 1, 1, color=TOOLBAR_BORDER, batch=self.ui_batch, group=bars)
        self.status_bg = shapes.Rectangle(0, 0, 1, 1, color=TOOLBAR_BG, batch=self.ui_batch, group=bars)
        self.field_border = shapes.Rectangle(0, 0, 1, 1, color=FIELD_BORDER, batch=self.ui_batch, group=border)
        # O fundo do TextEntry fica 4 px mais estreito que o campo; este cobre a faixa.
        self.field_bg = shapes.Rectangle(0, 0, 1, 1, color=WHITE[:3], batch=self.ui_batch, group=field_bg)

        self.entry = TextEntry(
            "",
            0,
            0,
            100,
            color=WHITE,
            text_color=(0, 0, 0, 255),
            caret_color=(0, 0, 0, 255),
            batch=self.ui_batch,
            group=field,
        )
        self.push_handlers(self.entry)
        self.entry.set_handler("on_commit", self._on_commit)

        self.button_bg = shapes.Rectangle(0, 0, 1, 1, color=BUTTON_COLOR, batch=self.ui_batch, group=button)
        self.button_label = pyglet.text.Label(
            "Ir",
            font_size=11,
            weight="bold",
            color=WHITE,
            anchor_x="center",
            anchor_y="center",
            batch=self.ui_batch,
            group=text,
        )
        self.status_label = pyglet.text.Label(
            "",
            font_size=10,
            anchor_x="left",
            anchor_y="center",
            batch=self.ui_batch,
            group=text,
        )

    def _layout_chrome(self) -> None:
        width, height = self.width, self.height
        center_y = height - TOOLBAR_HEIGHT / 2

        self.toolbar_bg.x, self.toolbar_bg.y = 0, height - TOOLBAR_HEIGHT
        self.toolbar_bg.width, self.toolbar_bg.height = width, TOOLBAR_HEIGHT
        self.toolbar_line.x, self.toolbar_line.y = 0, height - TOOLBAR_HEIGHT
        self.toolbar_line.width, self.toolbar_line.height = width, 1

        button_x = width - PADDING - BUTTON_WIDTH
        button_y = center_y - BUTTON_HEIGHT / 2
        self.button_bg.x, self.button_bg.y = button_x, button_y
        self.button_bg.width, self.button_bg.height = BUTTON_WIDTH, BUTTON_HEIGHT
        self.button_label.x, self.button_label.y = button_x + BUTTON_WIDTH / 2, center_y
        self._button_box = (button_x, button_y, button_x + BUTTON_WIDTH, button_y + BUTTON_HEIGHT)

        field_x = PADDING + FIELD_PAD
        entry_width = max(40, int(button_x - PADDING - FIELD_PAD - field_x))
        entry_y = int(center_y - self.entry.height / 2)
        self.entry.width = entry_width
        self.entry.position = (field_x, entry_y)
        self.field_border.x, self.field_border.y = field_x - FIELD_PAD, entry_y - FIELD_PAD
        self.field_border.width = entry_width + 2 * FIELD_PAD
        self.field_border.height = self.entry.height + 2 * FIELD_PAD
        self.field_bg.x, self.field_bg.y = field_x - FIELD_PAD + 1, entry_y - FIELD_PAD + 1
        self.field_bg.width = entry_width + 2 * FIELD_PAD - 2
        self.field_bg.height = self.entry.height + 2 * FIELD_PAD - 2

        self.status_bg.x, self.status_bg.y = 0, 0
        self.status_bg.width, self.status_bg.height = width, STATUS_HEIGHT
        self.status_label.x, self.status_label.y = PADDING, STATUS_HEIGHT / 2

        self._refit_status()
        self._refresh_button()

    def _set_status(self, text: str, kind: str) -> None:
        background, foreground = STATUS_STYLES[kind]
        self.status_bg.color = background
        self.status_label.color = foreground
        self._status_text = " ".join(text.split())
        self._refit_status()

    def _refit_status(self) -> None:
        """Corta o texto com reticências usando busca binária (poucas medições)."""
        max_width = max(20, self.width - 2 * PADDING)
        text = self._status_text
        label = self.status_label
        label.text = text
        if label.content_width <= max_width:
            return

        lo, hi = 0, len(text)  # maior n tal que text[:n] + "…" cabe
        while lo < hi:
            mid = (lo + hi + 1) // 2
            label.text = text[:mid].rstrip() + "…"
            if label.content_width <= max_width:
                lo = mid
            else:
                hi = mid - 1
        label.text = text[:lo].rstrip() + "…"

    def _refresh_button(self) -> None:
        if self._loading:
            self.button_bg.color = BUTTON_BUSY
            self.button_label.text = "..."
        else:
            self.button_bg.color = BUTTON_HOVER if self._hover_button else BUTTON_COLOR
            self.button_label.text = "Ir"

    # --- carregamento de páginas e formulários ---------------------------

    def _on_commit(self, widget: TextEntry, text: str) -> None:
        self.load(text)

    def load(self, raw_url: str) -> None:
        """Busca a URL em uma thread; o resultado é aplicado por `_poll_results`."""
        if self._loading:
            return
        self._loading = True
        self._refresh_button()
        self._set_status(f"Carregando {raw_url.strip()}".rstrip(), "loading")
        threading.Thread(target=self._fetch_worker, args=(raw_url,), daemon=True).start()

    def _fetch_worker(self, raw_url: str) -> None:
        try:
            self._results.put(("ok", fetch_page(raw_url, session=self.session)))
        except FetchError as exc:
            self._results.put(("error", str(exc)))
        except Exception as exc:
            self._results.put(("error", f"Erro inesperado: {exc!r}"))

    def _collect_form_data(self, button_item: RenderItem) -> tuple[str, str, dict[str, str]]:
        form_id = button_item.node.attrs.get("form_id")
        action = button_item.node.attrs.get("action", "")
        method = button_item.node.attrs.get("method", "GET").upper()

        target_url = urljoin(self.current_url, action) if action else self.current_url

        payload: dict[str, str] = {}
        idx = 1
        for item in self.items:
            if item.node.tag != "input":
                continue
            if form_id and item.node.attrs.get("form_id") != form_id:
                continue
            key_name = item.node.attrs.get("name") or f"campo_{idx}"
            payload[key_name] = item.node.text
            idx += 1

        return target_url, method, payload

    def _send_form_around(self, button_item: RenderItem) -> None:
        if self._loading:
            return
        target_url, method, payload = self._collect_form_data(button_item)
        if not target_url:
            self._set_status("Erro: nenhuma URL/action para enviar o formulário.", "error")
            return

        self._loading = True
        self._refresh_button()
        self._set_status(f"Enviando ({method}) para {target_url}...", "loading")
        threading.Thread(
            target=self._submit_form_worker,
            args=(target_url, method, payload),
            daemon=True,
        ).start()

    def _submit_form_worker(self, target_url: str, method: str, payload: dict[str, str]) -> None:
        try:
            res = submit_form(
                target_url,
                method=method,
                payload=payload,
                session=self.session,
            )
            self._results.put(("ok", res))
        except FetchError as exc:
            self._results.put(("error", str(exc)))
        except Exception as exc:
            self._results.put(("error", f"Erro inesperado ao enviar: {exc!r}"))

    def _poll_results(self, dt: float) -> None:
        while True:
            try:
                kind, payload = self._results.get_nowait()
            except queue.Empty:
                break
            self._finish_load(kind, payload)

        # Imagens que chegaram: uma única refeita de layout por ciclo, não uma por imagem.
        changed = False
        for result in self.loader.drain():
            if result.url in self._image_state:  # ignora o que sobrou de uma página anterior
                self._image_state[result.url] = result.image or (result.error or "Erro desconhecido")
                changed = True
        if changed:
            self.rebuild_layout()

    def _finish_load(self, kind: str, payload: object) -> None:
        self._loading = False
        self._refresh_button()

        if kind == "error":
            message = f"Erro: {payload}"
            print(f"[Grumete] {message}", file=sys.stderr)
            self._set_status(message, "error")
            return

        result: FetchResult = payload  # type: ignore[assignment]
        self.nodes = parse_document(result.markup)
        self.current_url = result.url
        self.entry.value = result.url
        self.scroll_y = 0.0
        self._reset_images()
        self.set_caption(f"Grumete — {urlparse(result.url).netloc}")
        self.rebuild_layout()

        message = f"{result.status} OK · {result.size / 1024:.1f} KB · {result.elapsed:.2f}s"
        if not self.nodes:
            message += " · a página não tem conteúdo de texto"
        self._set_status(message, "ok")

    # --- imagens ---------------------------------------------------------

    def _reset_images(self) -> None:
        self.loader.cancel_pending()
        self._image_state.clear()
        self._textures.clear()

    def _image_state_for(self, url: str) -> object:
        """LoadedImage, mensagem de erro (str) ou None se ainda estiver baixando."""
        state = self._image_state.get(url, _MISSING)
        if state is _MISSING:
            state = self.loader.get_cached(url)
            if state is None:
                self.loader.request(url, referer=self.current_url or None)
            self._image_state[url] = state
        return state

    def _texture_for(self, url: str, image: LoadedImage) -> pyglet.image.Texture:
        texture = self._textures.get(url)
        if texture is None:
            # pitch negativo: o Pillow entrega linhas de cima para baixo, o OpenGL espera o inverso
            data = pyglet.image.ImageData(
                image.width, image.height, "RGBA", image.data, pitch=-image.width * 4
            )
            texture = data.get_texture()
            self._textures[url] = texture
        return texture

    # --- coordenadas -----------------------------------------------------

    @property
    def viewport_height(self) -> float:
        return max(1.0, self.height - TOOLBAR_HEIGHT - STATUS_HEIGHT)

    def _to_pyglet_y(self, doc_top: float) -> float:
        """Documento -> janela, sem a rolagem (ela vem da view do ScrollGroup)."""
        return self.height - TOOLBAR_HEIGHT - doc_top

    def _doc_y(self, window_y: float) -> float:
        return (self.height - window_y) - TOOLBAR_HEIGHT + self.scroll_y

    def _max_scroll(self) -> float:
        return max(0.0, self.content_height - self.viewport_height)

    # --- layout do conteúdo ---------------------------------------------

    def _clear_items(self) -> None:
        for item in self.items:
            item.delete()
        self.items.clear()
        self.focused_input = None

    def rebuild_layout(self) -> None:
        focused_node = self.focused_input.node if self.focused_input else None
        self._clear_items()
        self.batch = pyglet.graphics.Batch()

        content_width = max(120, self.width - 2 * PADDING)
        cursor = Cursor()

        for node in self.nodes:
            style = style_for(node)
            if node.tag == "image":
                self._layout_image(node, style, cursor, content_width)
            elif node.display == "block":
                self._layout_block(node, style, cursor, content_width)
            else:
                self._layout_inline(node, style, cursor, content_width)

        bottom = cursor.row_bottom if cursor.in_inline_run else cursor.y
        self.content_height = bottom + PADDING
        self.scroll_y = min(self.scroll_y, self._max_scroll())

        if focused_node is not None:  # redimensionar ou chegar uma imagem não tira o foco
            for item in self.items:
                if item.node is focused_node:
                    self._set_focused_input(item)
                    break

    @staticmethod
    def _url_for(node: Node) -> str | None:
        if node.tag == "link":
            return node.attrs.get("url")
        if node.tag == "image":
            return node.attrs.get("href")
        return None

    def _make_box(
        self,
        left: float,
        doc_top: float,
        width: float,
        height: float,
        bg_color: tuple[int, int, int],
        border_color: tuple[int, int, int],
    ) -> tuple[pyglet.shapes.Rectangle, pyglet.shapes.Rectangle]:
        py_y = self._to_pyglet_y(doc_top + height)
        border = pyglet.shapes.Rectangle(
            left,
            py_y,
            width,
            height,
            color=border_color,
            batch=self.batch,
            group=self.doc_border_group,
        )
        rect = pyglet.shapes.Rectangle(
            left + 1,
            py_y + 1,
            max(1.0, width - 2),
            max(1.0, height - 2),
            color=bg_color,
            batch=self.batch,
            group=self.doc_bg_group,
        )
        return border, rect

    def _layout_image(self, node: Node, style: Style, cursor: Cursor, content_width: int) -> None:
        cursor.end_inline_run()

        raw_url = node.attrs.get("url", "").strip()
        url = urljoin(self.current_url, raw_url) if raw_url else ""
        state = self._image_state_for(url) if url else "Imagem sem endereço."
        alt = node.text

        hint_w = float(node.attrs["width"]) if node.attrs.get("width", "").isdigit() else 0.0
        hint_h = float(node.attrs["height"]) if node.attrs.get("height", "").isdigit() else 0.0

        if isinstance(state, LoadedImage):
            # A miniatura é redimensionada na GPU para a largura pedida pela página.
            target_w = min(hint_w or float(state.width), float(content_width))
            scale = target_w / state.width
            width, height = state.width * scale, state.height * scale
            sprite = pyglet.sprite.Sprite(
                self._texture_for(url, state),
                x=PADDING,
                y=self._to_pyglet_y(cursor.y + height),
                batch=self.batch,
                group=self.doc_fg_group,
            )
            sprite.scale = scale
            item = RenderItem(
                node=node,
                left=float(PADDING),
                top=cursor.y,
                width=width,
                height=height,
                url=self._url_for(node),
                sprite=sprite,
            )
        else:
            # Caixa reservada: com width/height na página o layout nem se mexe quando a imagem chega.
            if hint_w and hint_h:
                width = min(hint_w, float(content_width))
                height = min(width * hint_h / hint_w, IMAGE_MAX_PLACEHOLDER_HEIGHT)
            else:
                width = min(IMAGE_PLACEHOLDER_SIZE[0], float(content_width))
                height = IMAGE_PLACEHOLDER_SIZE[1]

            if state is None:
                caption = alt or "Carregando imagem…"
            else:
                caption = f"{alt or 'Imagem'}: {state}"
            border, rect = self._make_box(
                float(PADDING), cursor.y, width, height, IMAGE_PLACEHOLDER_BG, IMAGE_PLACEHOLDER_BORDER
            )
            label = make_label(
                caption,
                style,
                x=PADDING + width / 2,
                y=self._to_pyglet_y(cursor.y + height / 2),
                width=int(max(1, width - 16)),
                multiline=True,
                align="center",
                anchor_x="center",
                anchor_y="center",
                batch=self.batch,
                group=self.doc_fg_group,
            )
            item = RenderItem(
                node=node,
                left=float(PADDING),
                top=cursor.y,
                width=width,
                height=height,
                label=label,
                url=self._url_for(node),
                box_border=border,
                box_rect=rect,
            )

        self.items.append(item)
        cursor.y = item.top + item.height + MARGIN
        cursor.row_bottom = cursor.y
        cursor.x = float(PADDING)

    def _layout_block(self, node: Node, style: Style, cursor: Cursor, content_width: int) -> None:
        cursor.end_inline_run()

        if node.tag == SPACE_NODE_TAG:
            item = RenderItem(
                node=node,
                left=float(PADDING),
                top=cursor.y,
                width=float(content_width),
                height=float(SPACE_HEIGHT),
            )
        elif node.tag == "input":
            default_value = node.text
            _, text_h = measure(default_value or " ", style)
            box_h = float(max(INPUT_HEIGHT, text_h + 2 * CONTROL_PAD_Y))
            box_w = float(min(content_width, INPUT_MAX_WIDTH))
            border, rect = self._make_box(
                float(PADDING),
                cursor.y,
                box_w,
                box_h,
                INPUT_BG,
                INPUT_BORDER,
            )
            label = make_label(
                default_value,
                style,
                x=PADDING + box_w / 2,
                y=self._to_pyglet_y(cursor.y + box_h / 2),
                anchor_x="center",
                anchor_y="center",
                batch=self.batch,
                group=self.doc_fg_group,
            )
            item = RenderItem(
                node=node,
                label=label,
                left=float(PADDING),
                top=cursor.y,
                width=box_w,
                height=box_h,
                box_border=border,
                box_rect=rect,
            )
        else:
            label = make_label(
                node.text,
                style,
                x=PADDING,
                y=self._to_pyglet_y(cursor.y),
                width=content_width,
                multiline=True,
                batch=self.batch,
                group=self.doc_fg_group,
            )
            item = RenderItem(
                node=node,
                label=label,
                left=float(PADDING),
                top=cursor.y,
                width=float(content_width),
                height=float(label.content_height),
                url=self._url_for(node),
            )

        self.items.append(item)
        cursor.y = item.top + item.height + MARGIN
        cursor.row_bottom = cursor.y
        cursor.x = float(PADDING)

    def _layout_inline(self, node: Node, style: Style, cursor: Cursor, content_width: int) -> None:
        if node.tag == "button":
            btn_text = node.text or "Botão"
            text_w, text_h = measure(btn_text, style)
            natural_w = max(BUTTON_MIN_WIDTH, text_w + 2 * CONTROL_PAD_X)
            actual_h = max(BUTTON_HEIGHT, text_h + 2 * CONTROL_PAD_Y)
            remaining_w = (PADDING + content_width) - cursor.x

            if cursor.in_inline_run and natural_w > remaining_w:
                cursor.break_row()
                remaining_w = float(content_width)

            actual_w = min(natural_w, remaining_w)
            border, rect = self._make_box(
                cursor.x,
                cursor.y,
                actual_w,
                actual_h,
                BTN_VISUAL_BG,
                BTN_VISUAL_BORDER,
            )
            label = make_label(
                btn_text,
                style,
                x=cursor.x + actual_w / 2,
                y=self._to_pyglet_y(cursor.y + actual_h / 2),
                anchor_x="center",
                anchor_y="center",
                batch=self.batch,
                group=self.doc_fg_group,
            )
            item = RenderItem(
                node=node,
                label=label,
                left=cursor.x,
                top=cursor.y,
                width=actual_w,
                height=actual_h,
                box_border=border,
                box_rect=rect,
            )
            self.items.append(item)
            cursor.in_inline_run = True
            cursor.x = item.left + item.width + MARGIN
            cursor.row_bottom = max(cursor.row_bottom, item.top + item.height)
            return

        natural_w, _ = measure(node.text, style)
        remaining_w = (PADDING + content_width) - cursor.x

        if cursor.in_inline_run and natural_w > remaining_w:
            cursor.break_row()
            remaining_w = float(content_width)

        needs_wrap = natural_w > remaining_w
        draw_w = remaining_w if needs_wrap else natural_w

        label = make_label(
            node.text,
            style,
            x=cursor.x,
            y=self._to_pyglet_y(cursor.y),
            width=int(max(1, draw_w)) if needs_wrap else None,
            multiline=needs_wrap,
            batch=self.batch,
            group=self.doc_fg_group,
        )
        actual_w = float(label.content_width)
        actual_h = float(label.content_height)

        underline_line = None
        if style.underline:
            line_y = self._to_pyglet_y(cursor.y + actual_h - 1)
            underline_line = pyglet.shapes.Line(
                cursor.x,
                line_y,
                cursor.x + actual_w,
                line_y,
                thickness=1,
                color=style.color[:3],
                batch=self.batch,
                group=self.doc_fg_group,
            )

        item = RenderItem(
            node=node,
            label=label,
            left=cursor.x,
            top=cursor.y,
            width=actual_w,
            height=actual_h,
            url=self._url_for(node),
            underline_line=underline_line,
        )
        self.items.append(item)

        cursor.in_inline_run = True
        cursor.x = item.left + item.width + MARGIN
        cursor.row_bottom = max(cursor.row_bottom, item.top + item.height)

    # --- interação e formulário ------------------------------------------

    def _hit(self, x: float, window_y: float) -> RenderItem | None:
        """Item interativo sob o ponteiro (uma única varredura por evento)."""
        from_top = self.height - window_y
        if not (TOOLBAR_HEIGHT <= from_top <= self.height - STATUS_HEIGHT):
            return None
        doc_y = self._doc_y(window_y)
        for item in self.items:
            if item.top > doc_y:
                break  # os itens vêm ordenados por `top`; o resto está abaixo do ponteiro
            tag = item.node.tag
            if tag in CLICKABLE_TAGS:
                if not item.url:
                    continue
            elif tag not in {"input", "button"}:
                continue
            if item.contains(x, doc_y):
                return item
        return None

    def _set_focused_input(self, target: RenderItem | None) -> None:
        if self.focused_input is target:
            return
        if self.focused_input is not None and self.focused_input.box_border is not None:
            self.focused_input.box_border.color = INPUT_BORDER
        self.focused_input = target
        if self.focused_input is not None:
            self.entry.focus = False
            if self.focused_input.box_border is not None:
                self.focused_input.box_border.color = BUTTON_COLOR

    def _sync_input_label(self, item: RenderItem) -> None:
        if item.label is not None:
            item.label.text = item.node.text

    def on_resize(self, width: int, height: int) -> None:
        super().on_resize(width, height)
        if self._ready:
            self._layout_chrome()
            # Refazer o layout é caro: espera o usuário parar de arrastar a borda.
            pyglet.clock.unschedule(self._relayout)
            pyglet.clock.schedule_once(self._relayout, RESIZE_DEBOUNCE)

    def _relayout(self, dt: float) -> None:
        self.rebuild_layout()

    def on_close(self) -> None:
        pyglet.clock.unschedule(self._poll_results)
        pyglet.clock.unschedule(self._relayout)
        self.loader.close()
        super().on_close()

    def on_mouse_scroll(self, x: int, y: int, scroll_x: float, scroll_y: float) -> None:
        # Arredondar evita texto borrado por posições fracionárias.
        target = round(self.scroll_y - scroll_y * SCROLL_STEP)
        self.scroll_y = float(min(max(0.0, target), self._max_scroll()))

    def on_mouse_motion(self, x: int, y: int, dx: int, dy: int) -> None:
        hover_button = in_box(x, y, self._button_box)
        if hover_button != self._hover_button:
            self._hover_button = hover_button
            self._refresh_button()

        hit = self._hit(x, y)
        tag = hit.node.tag if hit is not None else None
        if hover_button or tag in {"link", "image", "button"}:
            cursor = self.hand_cursor
        elif tag == "input" or in_box(x, y, self.entry.aabb):
            cursor = self.text_cursor
        else:
            cursor = self.default_cursor

        if cursor is not self._current_cursor:  # só troca quando muda
            self._current_cursor = cursor
            self.set_mouse_cursor(cursor)

    def on_mouse_press(self, x: int, y: int, button: int, modifiers: int) -> None:
        if button != mouse.LEFT:
            return

        if in_box(x, y, self._button_box):
            self._set_focused_input(None)
            self.load(self.entry.value)
            return

        hit = self._hit(x, y)
        if hit is not None and hit.node.tag == "input":
            self._set_focused_input(hit)
            return

        self._set_focused_input(None)
        if hit is None:
            return

        if hit.node.tag == "button":
            self._send_form_around(hit)
        elif hit.url:
            self.follow_link(hit.url)

    def follow_link(self, url: str) -> None:
        """http/https carregam no próprio Grumete; mailto vai para o sistema."""
        target = urljoin(self.current_url, url)
        if urlparse(target).scheme.lower() in {"http", "https"}:
            self.entry.value = target
            self.load(target)
        elif not open_url(target):
            self._set_status(f"Erro: link não aberto (esquema não permitido): {target}", "error")

    def on_text(self, text: str) -> None:
        if self.focused_input is not None:
            clean = "".join(ch for ch in text if ch.isprintable())
            if clean:
                self.focused_input.node.text += clean
                self._sync_input_label(self.focused_input)

    def on_key_press(self, symbol: int, modifiers: int) -> None:
        if self.focused_input is not None:
            if symbol == key.BACKSPACE:
                self.focused_input.node.text = self.focused_input.node.text[:-1]
                self._sync_input_label(self.focused_input)
                return
            if symbol == key.ESCAPE:
                self._set_focused_input(None)
                return
        if self.entry.focus:
            if symbol == key.V and modifiers & (key.MOD_CTRL | key.MOD_COMMAND):
                self._paste_into_entry()
                return
            if symbol == key.ESCAPE:
                self.entry.focus = False  # Esc sai do campo em vez de fechar a janela
                return
        super().on_key_press(symbol, modifiers)

    def _paste_into_entry(self) -> None:
        try:
            clipboard = self.get_clipboard_text()
        except Exception:
            return
        lines = [line.strip() for line in (clipboard or "").splitlines() if line.strip()]
        if lines:
            self.entry.on_text(lines[0])

    def on_draw(self) -> None:
        self.clear()
        self.batch.draw()
        self.ui_batch.draw()  # por último: cobre o conteúdo que rola por baixo das barras


SAMPLE_PAGE = """
<page>

<title>
    Grumete "navegador" padrão para a Simplang
</title>

<subtitle:1>
    O que é?
</subtitle:1>

<paragrafer>
    O Grumete é um navegador feito em Python com pyglet ele renderiza páginas Simplang
    </paragrafer>

<space>

<subtitle:1>
O que é Simplang?
</subtitle:1>

<paragrafer>
    Linguagem de marcação criada por mim em sei lá 5 horas ela é bem simples mas cumpre bem seu papel mais detalhes em:
</paragrafer>

<link url=https://bing.com>
Bing
</link>

<space>

<subtitle:2>
    Porque Grumete?
</subtitle:2>

<paragrafer>
O porque deste nome horroroso é que Grumete era o nome dado a ajudantes de navegação antigamente.
</paragrafer>

<space>

<subtitle:3>
Funciona?
</subtitle:3>

<paragrafer>
Mais ou menos 
</paragrafer>

</page>"""


def load_markup(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in HTML_SUFFIXES:
        return html_to_simplang(text)
    return text


def main(argv: list[str] | None = None) -> None:
    cli = argparse.ArgumentParser(description="Grumete, o navegador da Simplang.")
    cli.add_argument("arquivo", nargs="?", type=Path, help="arquivo Simplang ou HTML")
    args = cli.parse_args(argv)

    markup = load_markup(args.arquivo) if args.arquivo else SAMPLE_PAGE
    PygletBrowser(markup)
    pyglet.app.run()


if __name__ == "__main__":
    main()