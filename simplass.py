"""Simplass: linguagem de estilos em cascata, simples e em inglês simples.

Por enquanto só existem duas propriedades: `color` (texto) e `background` (fundo).

    <style>
    page            { background: light gray }
    title           { color: dark blue }
    button          { color: white; background: blue }
    .danger         { background: red }
    .card paragrafer { color: #333 }       /* só os parágrafos dentro de .card */
    nav > link.cta  { background: green }
    #logo           { background: #ffcc00 }
    </style>

    <paragrafer class="danger">Cuidado</paragrafer>
    <paragrafer style="color: red">Só este</paragrafer>

Seletores: `tag`, `.classe`, `#id`, `tag.classe`, `*`, listas com vírgula e combinadores de
descendente (`a b`) e de filho (`a > b`). Pseudo-classes (`:hover`), atributos (`[x]`) e
irmãos (`+`, `~`) não são suportados e a regra é ignorada.
Componentes: title, subtitle (ou subtitle:2), paragrafer, link, button, input, image e page
(o fundo da janela; `body`, `html` e `:root` são apelidos de `page`). Nomes de HTML também
valem: h1..h6, p, a, img, li, div, span... (veja `element_for`).
Cores: os 148 nomes do CSS (`red`, `skyblue`), nomes soltos (`sky blue`, `light gray`,
`dark green`), `#rgb`, `#rrggbb`, `#rrggbbaa`, `rgb()`, `rgba()`, `hsl()`, `hsla()` e
`transparent`. `background` aceita o formato abreviado do CSS (pega a primeira cor) e
degradês (usa a média das cores).
Variáveis: `--brand: #0a58ca;` em qualquer regra e `var(--brand)` ou `var(--brand, red)`.
Declarações separadas por `;` ou por quebra de linha. Comentários: `/* ... */`.

Cascata: `!important` > id > classe > tag; em empate, a última regra. O atributo `style="..."`
vence as regras normais. `color` é herdado: um componente sem cor própria usa a do ancestral
mais próximo que tenha, e `background` aparece atrás dos filhos de texto (o conversor de
HTML guarda os ancestrais em `path`).

Inferência (o que torna a linguagem útil com poucas regras): se um componente não tem valor
para uma propriedade, ele recebe o valor mais comum entre os componentes do mesmo tipo que
têm, mas só nos tipos marcados com `infer=True` em COMPONENTS. Sem um mais comum (empate),
usa a média das cores empatadas. Se nenhum tem estilo, fica o padrão do navegador.

Dois dicionários controlam tudo: PROPERTY_SPECS (as propriedades) e COMPONENTS (as regras
de cada componente). Para uma nova propriedade ou componente, basta adicionar uma entrada.
"""

from __future__ import annotations

import colorsys
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache

from simplang import SPACE_NODE_TAG, Node, base_tag

Color = tuple[int, int, int, int]  # RGBA, 0-255
TRANSPARENT: Color = (0, 0, 0, 0)
Decl = tuple[Color, bool]  # (valor, importante)

# --- cores ---------------------------------------------------------------

_NAMED_TABLE = """
aliceblue:f0f8ff antiquewhite:faebd7 aqua:00ffff aquamarine:7fffd4 azure:f0ffff
beige:f5f5dc bisque:ffe4c4 black:000000 blanchedalmond:ffebcd blue:0000ff
blueviolet:8a2be2 brown:a52a2a burlywood:deb887 cadetblue:5f9ea0 chartreuse:7fff00
chocolate:d2691e coral:ff7f50 cornflowerblue:6495ed cornsilk:fff8dc crimson:dc143c
cyan:00ffff darkblue:00008b darkcyan:008b8b darkgoldenrod:b8860b darkgray:a9a9a9
darkgreen:006400 darkgrey:a9a9a9 darkkhaki:bdb76b darkmagenta:8b008b
darkolivegreen:556b2f darkorange:ff8c00 darkorchid:9932cc darkred:8b0000
darksalmon:e9967a darkseagreen:8fbc8f darkslateblue:483d8b darkslategray:2f4f4f
darkslategrey:2f4f4f darkturquoise:00ced1 darkviolet:9400d3 deeppink:ff1493
deepskyblue:00bfff dimgray:696969 dimgrey:696969 dodgerblue:1e90ff firebrick:b22222
floralwhite:fffaf0 forestgreen:228b22 fuchsia:ff00ff gainsboro:dcdcdc ghostwhite:f8f8ff
gold:ffd700 goldenrod:daa520 gray:808080 green:008000 greenyellow:adff2f grey:808080
honeydew:f0fff0 hotpink:ff69b4 indianred:cd5c5c indigo:4b0082 ivory:fffff0 khaki:f0e68c
lavender:e6e6fa lavenderblush:fff0f5 lawngreen:7cfc00 lemonchiffon:fffacd
lightblue:add8e6 lightcoral:f08080 lightcyan:e0ffff lightgoldenrodyellow:fafad2
lightgray:d3d3d3 lightgreen:90ee90 lightgrey:d3d3d3 lightpink:ffb6c1 lightsalmon:ffa07a
lightseagreen:20b2aa lightskyblue:87cefa lightslategray:778899 lightslategrey:778899
lightsteelblue:b0c4de lightyellow:ffffe0 lime:00ff00 limegreen:32cd32 linen:faf0e6
magenta:ff00ff maroon:800000 mediumaquamarine:66cdaa mediumblue:0000cd
mediumorchid:ba55d3 mediumpurple:9370db mediumseagreen:3cb371 mediumslateblue:7b68ee
mediumspringgreen:00fa9a mediumturquoise:48d1cc mediumvioletred:c71585
midnightblue:191970 mintcream:f5fffa mistyrose:ffe4e1 moccasin:ffe4b5 navajowhite:ffdead
navy:000080 oldlace:fdf5e6 olive:808000 olivedrab:6b8e23 orange:ffa500 orangered:ff4500
orchid:da70d6 palegoldenrod:eee8aa palegreen:98fb98 paleturquoise:afeeee
palevioletred:db7093 papayawhip:ffefd5 peachpuff:ffdab9 peru:cd853f pink:ffc0cb
plum:dda0dd powderblue:b0e0e6 purple:800080 rebeccapurple:663399 red:ff0000
rosybrown:bc8f8f royalblue:4169e1 saddlebrown:8b4513 salmon:fa8072 sandybrown:f4a460
seagreen:2e8b57 seashell:fff5ee sienna:a0522d silver:c0c0c0 skyblue:87ceeb
slateblue:6a5acd slategray:708090 slategrey:708090 snow:fffafa springgreen:00ff7f
steelblue:4682b4 tan:d2b48c teal:008080 thistle:d8bfd8 tomato:ff6347 turquoise:40e0d0
violet:ee82ee wheat:f5deb3 white:ffffff whitesmoke:f5f5f5 yellow:ffff00
yellowgreen:9acd32
"""
NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    name: (int(hexa[0:2], 16), int(hexa[2:4], 16), int(hexa[4:6], 16))
    for name, hexa in (item.split(":") for item in _NAMED_TABLE.split())
}
LIGHTEN = 0.55  # "light X" (quando não existe `lightx` no CSS): mistura 55% com branco
DARKEN = 0.45  # "dark X": mistura 45% com preto
_VAR_RE = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)", re.IGNORECASE)
_COLOR_WORDS = re.compile(r"#[0-9a-f]{3,8}\b|(?:rgb|hsl)a?\([^)]*\)|[a-z]+", re.IGNORECASE)


def _mix(rgb: tuple[int, int, int], other: tuple[int, int, int], amount: float) -> tuple[int, int, int]:
    return tuple(round(a + (b - a) * amount) for a, b in zip(rgb, other))  # type: ignore[return-value]


def _clamp(value: float) -> int:
    return max(0, min(255, int(value + 0.5)))  # 127.5 -> 128 (round() arredondaria para o par)


def _number(token: str) -> float | None:
    """'50%' -> 50.0 (o chamador decide o que a porcentagem significa)."""
    try:
        return float(token[:-1]) if token.endswith("%") else float(token)
    except ValueError:
        return None


def _channel(token: str) -> int | None:
    value = _number(token)
    if value is None:
        return None
    return _clamp(value * 255 / 100) if token.endswith("%") else _clamp(value)


def _alpha(token: str) -> int | None:
    value = _number(token)
    if value is None:
        return None
    return _clamp(value * 255 / 100) if token.endswith("%") else _clamp(value * 255)


def _hsl(parts: list[str]) -> tuple[int, int, int] | None:
    hue_token = parts[0].removesuffix("deg")
    hue = _number(hue_token)
    sat, light = _number(parts[1]), _number(parts[2])
    if hue is None or sat is None or light is None:
        return None
    r, g, b = colorsys.hls_to_rgb((hue % 360) / 360, max(0, min(100, light)) / 100, max(0, min(100, sat)) / 100)
    return _clamp(r * 255), _clamp(g * 255), _clamp(b * 255)


def resolve_vars(text: str, variables: dict[str, str] | None) -> str:
    """Troca `var(--x)` / `var(--x, padrão)` pelo valor da variável (até 5 níveis)."""
    for _ in range(5):
        if "var(" not in text.lower():
            break

        def repl(match: re.Match[str]) -> str:
            value = (variables or {}).get(match.group(1))
            return value if value is not None else (match.group(2) or "")

        text = _VAR_RE.sub(repl, text)
    return text


def parse_color(text: str) -> Color | None:
    """Converte o texto em RGBA, ou devolve None se não for uma cor válida."""
    t = " ".join(text.strip().lower().split())
    if not t:
        return None

    if t in {"transparent", "none"}:
        return TRANSPARENT

    if t.startswith("#"):
        digits = t[1:]
        if not re.fullmatch(r"[0-9a-f]+", digits) or len(digits) not in {3, 4, 6, 8}:
            return None
        if len(digits) in {3, 4}:
            digits = "".join(ch * 2 for ch in digits)
        values = [int(digits[i : i + 2], 16) for i in range(0, len(digits), 2)]
        return (values[0], values[1], values[2], values[3] if len(values) == 4 else 255)

    match = re.fullmatch(r"(rgb|hsl)a?\(([^)]*)\)", t)
    if match:
        parts = [p for p in re.split(r"[,\s/]+", match.group(2).strip()) if p]
        if len(parts) not in {3, 4}:
            return None
        if match.group(1) == "rgb":
            rgb = [_channel(p) for p in parts[:3]]
            if any(c is None for c in rgb):
                return None
            triple = (rgb[0], rgb[1], rgb[2])
        else:
            triple = _hsl(parts[:3])
            if triple is None:
                return None
        alpha = 255
        if len(parts) == 4:
            parsed = _alpha(parts[3])
            if parsed is None:
                return None
            alpha = parsed
        return (*triple, alpha)  # type: ignore[return-value]

    words = t.replace("-", " ").split()
    joined = "".join(words)
    if joined in NAMED_COLORS:
        return (*NAMED_COLORS[joined], 255)
    if words[0] in {"light", "dark"} and len(words) > 1:
        base = NAMED_COLORS.get("".join(words[1:]))
        if base is None:
            return None
        if words[0] == "light":
            return (*_mix(base, (255, 255, 255), LIGHTEN), 255)
        return (*_mix(base, (0, 0, 0), DARKEN), 255)
    return None


def _split_top_level(text: str, separators: str) -> list[str]:
    """Divide em `separators` ignorando o que está dentro de parênteses (rgb(...), url(...))."""
    parts: list[str] = []
    depth, start = 0, 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch in separators and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def parse_background(text: str) -> Color | None:
    """`background` do CSS: uma cor, o formato abreviado (primeira cor) ou um degradê (média)."""
    t = re.sub(r"url\([^)]*\)", " ", text, flags=re.IGNORECASE).strip()
    color = parse_color(t)
    if color is not None:
        return color
    if "gradient(" in t.lower():
        colors = [c for c in (parse_color(w) for w in _COLOR_WORDS.findall(t)) if c is not None]
        return average_colors(colors) if colors else None
    for token in _split_top_level(" ".join(t.split()), " "):
        color = parse_color(token)
        if color is not None:
            return color
    return None


def format_color(color: Color) -> str:
    if color[3] == 0:
        return "transparent"
    base = "#{:02x}{:02x}{:02x}".format(*color[:3])
    return base if color[3] == 255 else base + f"{color[3]:02x}"


def average_colors(colors: list[Color]) -> Color:
    """Média por canal. Cores totalmente transparentes só entram se não houver outras."""
    visible = [c for c in colors if c[3] > 0] or colors
    n = len(visible)
    return tuple(round(sum(c[i] for c in visible) / n) for i in range(4))  # type: ignore[return-value]


def _linear(channel: int) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(color: Color | tuple[int, int, int]) -> float:
    r, g, b = color[:3]
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def contrast_ratio(a: Color | tuple[int, int, int], b: Color | tuple[int, int, int]) -> float:
    """Razão de contraste WCAG entre duas cores (1 a 21)."""
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def readable_on(backdrop: Color | tuple[int, int, int]) -> Color:
    """Preto ou branco, o que tiver mais contraste com `backdrop`."""
    dark: Color = (17, 24, 39, 255)
    light: Color = (255, 255, 255, 255)
    return dark if contrast_ratio(dark, backdrop) >= contrast_ratio(light, backdrop) else light


def lighten(color: Color | tuple[int, int, int], amount: float = 0.25) -> tuple[int, int, int]:
    return _mix(tuple(color[:3]), (255, 255, 255), amount)  # type: ignore[arg-type]


def darken(color: Color | tuple[int, int, int], amount: float = 0.25) -> tuple[int, int, int]:
    return _mix(tuple(color[:3]), (0, 0, 0), amount)  # type: ignore[arg-type]


# --- dicionários de configuração ---------------------------------------------


@dataclass(frozen=True)
class Property:
    """Uma propriedade da Simplass. Para criar outra, basta uma entrada em PROPERTY_SPECS."""

    parse: Callable[[str], Color | None]
    inherited: bool = False  # herda do ancestral (como `color` no CSS)
    through: bool = False  # o valor do ancestral aparece atrás dos filhos (como `background`)
    aliases: tuple[str, ...] = ()

    @property
    def flows_down(self) -> bool:
        return self.inherited or self.through


PROPERTY_SPECS: dict[str, Property] = {
    "color": Property(parse_color, inherited=True, aliases=("colour", "text-color")),
    "background": Property(parse_background, through=True, aliases=("background-color", "bg")),
}
PROPERTIES = tuple(PROPERTY_SPECS)
PROPERTY_ALIASES = {alias: name for name, spec in PROPERTY_SPECS.items() for alias in (name, *spec.aliases)}


@dataclass(frozen=True)
class Component:
    """Como a Simplass trata um tipo de componente. Para configurar outro, edite COMPONENTS."""

    infer: bool = False  # sem estilo -> recebe a moda/média dos do mesmo tipo
    inherit: bool = True  # herda `color` dos ancestrais e da página


COMPONENTS: dict[str, Component] = {
    "title": Component(infer=True),
    "subtitle": Component(infer=True),
    "paragrafer": Component(),
    "image": Component(),
    "link": Component(infer=True, inherit=False),
    "button": Component(infer=True, inherit=False),
    "input": Component(infer=True, inherit=False),
}
DEFAULT_COMPONENT = Component()

TAG_ALIASES = {"paragraph": "paragrafer", "body": "page", "html": "page"}  # nomes de seletor
# Nomes de HTML que um componente nativo também atende (só quando não veio de um conversor).
NATIVE_HTML_NAMES = {
    "title": ("h1",),
    "paragrafer": ("p", "paragraph"),
    "link": ("a",),
    "image": ("img",),
    "subtitle:1": ("h2",),
    "subtitle:2": ("h3",),
    "subtitle:3": ("h4", "h5", "h6"),
}


# --- declarações ------------------------------------------------------------


def parse_declarations(
    text: str,
    warnings: list[str] | None = None,
    context: str = "",
    variables: dict[str, str] | None = None,
) -> dict[str, Decl]:
    """`color: red; background: blue !important` -> {'color': (cor, False), ...}.

    Declarações `--nome: valor` alimentam `variables` (se for dado) e não geram propriedade.
    """
    out: dict[str, Decl] = {}
    where = f" ({context})" if context else ""
    for chunk in _split_top_level(text, ";\n"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if ":" in chunk:
            prop, _, value = chunk.partition(":")
        else:
            prop, _, value = chunk.partition(" ")  # "color red" também vale
        prop, value = prop.strip().lower(), value.strip()

        if prop.startswith("--"):
            if variables is not None:
                variables[prop] = value
            continue

        important = bool(re.search(r"!\s*important\s*$", value, flags=re.IGNORECASE))
        value = re.sub(r"\s*!\s*important\s*$", "", value, flags=re.IGNORECASE)
        value = resolve_vars(value, variables)

        canonical = PROPERTY_ALIASES.get(prop)
        if canonical is None:
            if warnings is not None:
                warnings.append(f"propriedade desconhecida '{prop}'{where}")
            continue
        color = PROPERTY_SPECS[canonical].parse(value)
        if color is None:
            if warnings is not None:
                warnings.append(f"cor inválida '{value}' em {canonical}{where}")
            continue
        out[canonical] = (color, important)
    return out


def format_declarations(decls: dict[str, Decl]) -> str:
    return "; ".join(
        f"{prop}: {format_color(color)}{' !important' if important else ''}"
        for prop, (color, important) in decls.items()
    )


# --- elementos e seletores ----------------------------------------------------


@dataclass(frozen=True)
class Element:
    """O que um seletor enxerga de um componente (ou de um ancestral dele)."""

    tags: frozenset[str]
    classes: frozenset[str] = frozenset()
    ident: str = ""
    inline: tuple[tuple[str, Color], ...] = ()  # estilo inline herdável (só em ancestrais)


@dataclass(frozen=True)
class Compound:
    tag: str | None
    classes: frozenset[str]
    ident: str | None

    def matches(self, el: Element) -> bool:
        if self.tag is not None and self.tag not in el.tags:
            return False
        if self.ident is not None and self.ident != el.ident:
            return False
        return self.classes <= el.classes

    def format(self) -> str:
        return (self.tag or ("" if self.classes or self.ident else "*")) + "".join(
            f".{c}" for c in sorted(self.classes)
        ) + (f"#{self.ident}" if self.ident else "")


@dataclass(frozen=True)
class Selector:
    compounds: tuple[Compound, ...]
    combinators: tuple[str, ...]  # entre compounds[i] e compounds[i+1]: " " (descendente) ou ">"

    @property
    def specificity(self) -> int:
        return sum(
            (100 if c.ident else 0) + 10 * len(c.classes) + (1 if c.tag else 0) for c in self.compounds
        )

    def matches(self, el: Element, ancestors: tuple[Element, ...]) -> bool:
        return self.compounds[-1].matches(el) and self._match_up(len(self.compounds) - 2, ancestors)

    def _match_up(self, i: int, ancestors: tuple[Element, ...]) -> bool:
        if i < 0:
            return True
        compound = self.compounds[i]
        if self.combinators[i] == ">":
            return bool(ancestors) and compound.matches(ancestors[-1]) and self._match_up(i - 1, ancestors[:-1])
        for j in range(len(ancestors) - 1, -1, -1):
            if compound.matches(ancestors[j]) and self._match_up(i - 1, ancestors[:j]):
                return True
        return False

    def format(self) -> str:
        out = [self.compounds[0].format()]
        for comb, compound in zip(self.combinators, self.compounds[1:]):
            out.append(f" {comb} " if comb == ">" else " ")
            out.append(compound.format())
        return "".join(out)


COMPOUND_RE = re.compile(r"(\*|[a-z][\w-]*(?::\d+)?)?((?:[.#][\w-]+)*)", re.IGNORECASE)


def parse_compound(raw: str) -> Compound | None:
    if raw.lower() == ":root":
        return Compound("page", frozenset(), None)
    match = COMPOUND_RE.fullmatch(raw)
    if not match or not raw:
        return None
    tag, rest = match.group(1), match.group(2)
    if tag is not None:
        tag = tag.lower()
        tag = None if tag == "*" else TAG_ALIASES.get(tag, tag)
    classes: set[str] = set()
    ident: str | None = None
    for kind, name in re.findall(r"([.#])([\w-]+)", rest):
        if kind == ".":
            classes.add(name)
        else:
            ident = name
    return Compound(tag, frozenset(classes), ident)


def parse_selector(raw: str) -> Selector | None:
    """`nav > a.cta`, `.card p`, `#x`... Devolve None para o que não é suportado."""
    tokens = raw.replace(">", " > ").split()
    if not tokens or tokens[0] == ">" or tokens[-1] == ">":
        return None
    compounds: list[Compound] = []
    combinators: list[str] = []
    pending = " "
    for token in tokens:
        if token == ">":
            if pending == ">":
                return None
            pending = ">"
            continue
        compound = parse_compound(token)
        if compound is None:
            return None
        if compounds:
            combinators.append(pending)
        compounds.append(compound)
        pending = " "
    return Selector(tuple(compounds), tuple(combinators))


@lru_cache(maxsize=4096)
def _ancestor(token: str) -> Element | None:
    """Um item do atributo `path`: `tag.classe#id{color:#fff}` (veja html2simplang)."""
    match = re.fullmatch(r"([\w-]+)((?:\.[\w-]+)*)(?:#([\w-]+))?(?:\{([^}]*)\})?", token)
    if not match:
        return None
    tag = match.group(1).lower()
    tags = {tag} | ({"page"} if tag in {"html", "body"} else set())
    classes = frozenset(c for c in match.group(2).split(".") if c)
    inline = tuple(
        (prop, decl[0])
        for prop, decl in parse_declarations(match.group(4) or "").items()
        if PROPERTY_SPECS[prop].flows_down
    )
    return Element(frozenset(tags), classes, match.group(3) or "", inline)


def ancestors_for(node: Node) -> tuple[Element, ...]:
    path = node.attrs.get("path", "")
    return tuple(el for el in map(_ancestor, path.split()) if el is not None)


def element_for(node: Node) -> Element:
    tags = {node.tag, base_tag(node.tag)}
    source = node.attrs.get("as", "").lower()
    if source:
        tags.add(source)  # veio do HTML: responde pelo nome exato (h2, p, li, span...)
    else:
        tags.update(NATIVE_HTML_NAMES.get(node.tag, NATIVE_HTML_NAMES.get(base_tag(node.tag), ())))
    return Element(frozenset(tags), frozenset(node.attrs.get("class", "").split()), node.attrs.get("id", ""))


# --- folha de estilo ----------------------------------------------------------


def strip_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def strip_at_rules(text: str) -> str:
    """Remove `@media {...}`, `@import ...;` e afins, que a Simplass não entende."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != "@":
            out.append(text[i])
            i += 1
            continue
        depth = 0
        while i < n:
            ch = text[i]
            i += 1
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth <= 0:
                    break
            elif ch == ";" and depth == 0:
                break
    return "".join(out)


RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")


@dataclass(frozen=True)
class Rule:
    selector: Selector
    declarations: dict[str, Decl]
    order: int


class Stylesheet:
    def __init__(self) -> None:
        self.rules: list[Rule] = []
        self.variables: dict[str, str] = {}
        self.warnings: list[str] = []
        self._cache: dict[tuple[Element, tuple[Element, ...]], dict[str, Decl]] = {}

    def add_text(self, text: str) -> None:
        matches = list(RULE_RE.finditer(strip_at_rules(strip_comments(text))))
        for match in matches:  # primeiro as variáveis: podem ser declaradas depois do uso
            parse_declarations(match.group(2), variables=self.variables)
        for match in matches:
            selectors_raw, body = match.group(1), match.group(2)
            decls = parse_declarations(body, self.warnings, selectors_raw.strip(), self.variables)
            if not decls:
                continue
            for raw in selectors_raw.split(","):
                selector = parse_selector(raw)
                if selector is None:
                    self.warnings.append(f"seletor não suportado '{raw.strip()}'")
                    continue
                self.rules.append(Rule(selector, decls, len(self.rules)))
        self._cache.clear()

    def explicit(self, el: Element, ancestors: tuple[Element, ...] = ()) -> dict[str, Decl]:
        """Valores das regras para este elemento (sem inferência), com a cascata resolvida."""
        key = (el, ancestors)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        best: dict[str, tuple[tuple[bool, int, int], Decl]] = {}
        for rule in self.rules:
            if not rule.selector.matches(el, ancestors):
                continue
            for prop, decl in rule.declarations.items():
                rank = (decl[1], rule.selector.specificity, rule.order)
                if prop not in best or rank > best[prop][0]:
                    best[prop] = (rank, decl)
        result = {prop: decl for prop, (_, decl) in best.items()}
        for prop, color in el.inline:  # estilo inline de um ancestral
            if prop not in result or not result[prop][1]:
                result[prop] = (color, False)
        self._cache[key] = result
        return result


# --- resolução por página --------------------------------------------------------


@dataclass(frozen=True)
class NodeStyle:
    color: Color | None = None
    background: Color | None = None


@dataclass
class StyledPage:
    nodes: list[Node]  # sem os blocos <style> e sem o nó da página
    styles: list[NodeStyle]  # um por nó, na mesma ordem
    page: NodeStyle  # estilo da página (fundo da janela)
    warnings: list[str] = field(default_factory=list)


def representative(values: list[Color]) -> Color:
    """A moda; em caso de empate, a média das cores empatadas."""
    counts = Counter(values)
    top = max(counts.values())
    leaders = [color for color, count in counts.items() if count == top]
    return leaders[0] if len(leaders) == 1 else average_colors(leaders)


def merge_inline(base: dict[str, Decl], inline: dict[str, Decl]) -> dict[str, Decl]:
    """`style=""` vence as regras normais, mas não uma regra com !important."""
    merged = dict(base)
    for prop, decl in inline.items():
        if prop in merged and merged[prop][1] and not decl[1]:
            continue
        merged[prop] = decl
    return merged


def apply_styles(nodes: list[Node]) -> StyledPage:
    sheet = Stylesheet()
    content: list[Node] = []
    page_node: Node | None = None
    for node in nodes:
        if node.tag == "style":
            sheet.add_text(node.text)
        elif node.tag == "page":
            page_node = node
        else:
            content.append(node)

    def own_values(node: Node, element: Element, ancestors: tuple[Element, ...]) -> dict[str, Color]:
        decls = dict(sheet.explicit(element, ancestors))
        inline = node.attrs.get("style")
        if inline:
            decls = merge_inline(
                decls, parse_declarations(inline, sheet.warnings, f"style de <{node.tag}>", sheet.variables)
            )
        return {prop: decl[0] for prop, decl in decls.items()}

    page_values: dict[str, Color] = {}
    if page_node is not None:
        page_values = own_values(page_node, element_for(page_node), ())
    else:
        page_values = {p: d[0] for p, d in sheet.explicit(Element(frozenset({"page"}))).items()}
    page = NodeStyle(page_values.get("color"), page_values.get("background"))

    prepared: list[tuple[Element, tuple[Element, ...], dict[str, Color]] | None] = []
    by_kind: dict[str, dict[str, list[Color]]] = {}
    for node in content:
        if node.tag == SPACE_NODE_TAG:
            prepared.append(None)
            continue
        element, ancestors = element_for(node), ancestors_for(node)
        values = own_values(node, element, ancestors)
        prepared.append((element, ancestors, values))
        group = by_kind.setdefault(base_tag(node.tag), {prop: [] for prop in PROPERTIES})
        for prop, color in values.items():
            group[prop].append(color)
    inferred = {
        kind: {prop: representative(colors) for prop, colors in props.items() if colors}
        for kind, props in by_kind.items()
    }

    def inherited(prop: str, ancestors: tuple[Element, ...]) -> Color | None:
        for i in range(len(ancestors) - 1, -1, -1):
            decl = sheet.explicit(ancestors[i], ancestors[:i]).get(prop)
            if decl is not None:
                return decl[0]
        return None

    styles: list[NodeStyle] = []
    for node, info in zip(content, prepared):
        if info is None:
            styles.append(NodeStyle())
            continue
        _, ancestors, values = info
        kind = base_tag(node.tag)
        component = COMPONENTS.get(kind, DEFAULT_COMPONENT)
        resolved: dict[str, Color | None] = {}
        for prop, spec in PROPERTY_SPECS.items():
            value = values.get(prop)
            flows = spec.flows_down and component.inherit
            if value is None and flows:
                value = inherited(prop, ancestors)
            if value is None and component.infer:
                value = inferred.get(kind, {}).get(prop)
            if value is None and spec.inherited and component.inherit:
                value = page_values.get(prop)  # o fundo da página é o da janela, não de cada texto
            resolved[prop] = value
        styles.append(NodeStyle(resolved.get("color"), resolved.get("background")))

    return StyledPage(content, styles, page, sheet.warnings)


# --- tradução de CSS comum (usada pelo conversor de HTML) --------------------------


@dataclass
class Translated:
    """CSS do HTML reduzido ao que a Simplass entende, mais o que o conversor precisa saber."""

    text: str = ""  # regras em Simplass
    variables: dict[str, str] = field(default_factory=dict)
    ancestor_tags: set[str] = field(default_factory=set)  # tags que importam como ancestral
    last_tags: set[str] = field(default_factory=set)  # tags alvo de alguma regra
    classes: set[str] = field(default_factory=set)
    ids: set[str] = field(default_factory=set)
    uses_child: bool = False  # alguma regra usa `>`: o caminho de ancestrais não pode ser podado


def translate_css(css: str) -> Translated:
    """Extrai de um CSS comum as regras que a Simplass entende, mantendo os nomes de HTML.

    Entram regras cujo seletor seja suportado (tag, .classe, #id, descendente e filho) e que
    tenham `color` / `background` válidos; variáveis, hsl(), nomes de cor e degradês já saem
    resolvidos. O resto (pseudo-classes, atributos, @media...) é ignorado.
    """
    result = Translated()
    matches = list(RULE_RE.finditer(strip_at_rules(strip_comments(css))))
    for match in matches:
        parse_declarations(match.group(2), variables=result.variables)
    out: list[str] = []
    for match in matches:
        decls = parse_declarations(match.group(2), variables=result.variables)
        if not decls:
            continue
        selectors: list[Selector] = []
        for raw in match.group(1).split(","):
            selector = parse_selector(raw)
            if selector is None:
                continue
            selectors.append(selector)
            for i, compound in enumerate(selector.compounds):
                last = i == len(selector.compounds) - 1
                if compound.tag and (compound.tag != "page" or not last):
                    result.ancestor_tags.add(compound.tag)
                    if last:
                        result.last_tags.add(compound.tag)
                result.classes |= compound.classes
                if compound.ident:
                    result.ids.add(compound.ident)
            result.uses_child |= ">" in selector.combinators
        if selectors:
            out.append(f"{', '.join(s.format() for s in selectors)} {{ {format_declarations(decls)} }}")
    result.text = "\n".join(out)
    return result