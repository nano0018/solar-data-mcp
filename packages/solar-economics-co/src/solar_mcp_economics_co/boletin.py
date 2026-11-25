"""Pure parsers for the Superservicios "Boletin Tarifario - Energia Electrica" PDF text.

Everything here works on the TEXT of the pages (pypdf output), is I/O-free and is unit-testable
against small excerpts of the real bulletin. Layout facts (verified on the 1T-2026 bulletin):

- Tablas 3-6 list the comercializadores: "N ID_Empresa SIGLA RAZON SOCIAL mercado(s)". The
  mercado text wraps over several lines; the row counter N is irregular (ignored).
- Tabla 13 is the NT1 OR average CU per mercado (ADD label on its own line or as a prefix;
  names wrap: "NORTE DE" / "SANTANDER ...").
- Tablas 34-37 give the Cv (comercializacion) per sigla/mercado; the sigla may sit on its own
  line(s) and apply to the following rows, and two rows can share a line.

Decimal comma and dot thousands ("1.018,35"). A value of 0,00 or "-" means "not reported".
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from solar_mcp_core.errors import BadInput

QUARTER_WORDS = {"primer": 1, "segundo": 2, "tercer": 3, "cuarto": 4}

_PAGE_RE = re.compile(r"^\s*Página\s*\|\s*\d+\s*$")
_V = r"(?:\d[\d.]*,\d+|-)"
_P = r"(?:-?\d[\d.]*,\d+\s?%|-)"
_TRIPLE = re.compile(rf"(?<!\S)({_V})\s+({_V})\s+({_P})(?!\S)")
_DECIMAL = re.compile(r"\d,\d")
_NUMERIC_ONLY = re.compile(r"^[\d.,\s%-]+$")
_QUARTER_HDR = re.compile(r"TRIMESTRE\s+(\d)\s+(\d{4})", re.IGNORECASE)
_HEADER_NOISE = re.compile(r"^(TRIMESTRE\s+\d.*|\d{4}|\$/kWh|VARIACI[OÓ]N.*)$", re.IGNORECASE)
_ROW_RE = re.compile(r"^\s*(?:(\d{1,2})\s+)?(\d{3,5})\*?(?:\s+(.*))?$")
_N_ONLY_RE = re.compile(r"^\s*(\d{1,2})(?:\s+(.*))?$")
_TABLE_TITLE_RE = re.compile(r"^Tabla\s+([3-6])\.\s+(Grandes|Medianos|Peque|Micro)")
_CV_TITLE_RE = re.compile(r"^Tabla\s+3([4-7])\.\s+Variaci[oó]n Componente de Comercializaci[oó]n")
_ESP_MARKERS = {"E.S.P.", "E.S.P", "ESP", "ESP."}
_MULTIWORD_SIGLAS = (("EE", "PUTUMAYO"), ("ASC", "INGENIERIA"))
_ADD_NAMES = (("SIN", "ADD"), ("CENTRO",), ("OCCIDENTE",), ("ORIENTE",), ("SUR",))
_TIPO_TOKENS = {"c-or", "c-puro", "c-", "puro"}

T = TypeVar("T")


def fold(text: str) -> str:
    """Lowercase, strip accents and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())


def norm(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True, order=True)
class Quarter:
    year: int
    q: int

    @property
    def label(self) -> str:
        return f"{self.year}-T{self.q}"

    @property
    def month(self) -> str:
        """Representative month: the last month of the quarter ('2026-03')."""
        return f"{self.year}-{self.q * 3:02d}"

    def previous(self) -> "Quarter":
        return Quarter(self.year, self.q - 1) if self.q > 1 else Quarter(self.year - 1, 4)


def parse_quarter_label(label: str) -> Quarter:
    match = re.fullmatch(r"(\d{4})-T([1-4])", label.strip().upper())
    if not match:
        raise BadInput(
            field="trimestre", value=label, allowed="'YYYY-Tn' with n 1-4, e.g. '2026-T1'"
        )
    return Quarter(int(match.group(1)), int(match.group(2)))


@dataclass
class CuRow:
    add: str
    mercado: str
    cu_prev: float | None
    cu_curr: float | None
    variacion_pct: float | None


@dataclass
class CvRow:
    grupo: int
    tipo: str | None
    sigla: str
    mercado: str
    cv_prev: float | None
    cv_curr: float | None
    variacion_pct: float | None


@dataclass
class Comercializador:
    id_empresa: str
    sigla: str
    grupo: int
    razon: list[str] = field(default_factory=list)
    merc: list[str] = field(default_factory=list)
    merc_started: bool = False

    @property
    def razon_social(self) -> str:
        return " ".join(self.razon)

    @property
    def mercados_raw(self) -> str:
        return " ".join(self.merc)


@dataclass
class TableParse(Generic[T]):
    rows: list[T]
    quarters: list[tuple[Quarter, Quarter]]  # (previous, current) per table header found
    unparsed: list[str]


def num(token: str) -> float | None:
    """'1.018,35' -> 1018.35; '-' -> None."""
    if token == "-":
        return None
    return float(token.replace(".", "").replace(",", "."))


def pct(token: str) -> float | None:
    if token == "-":
        return None
    return num(token.replace("%", "").strip())


def present(value: float | None) -> float | None:
    """0,00 and '-' mean 'no information certified' in the bulletin."""
    return None if value is None or value == 0 else value


def parse_title_quarter(text: str) -> Quarter | None:
    """Quarter of the bulletin from the cover ("Primer Trimestre ... ENERO - MARZO I 2026")."""
    folded = fold(text)
    word = re.search(r"(primer|segundo|tercer|cuarto)\s+trimestre", folded)
    if not word:
        return None
    year = re.search(r"[A-ZÁ]+\s*-\s*[A-ZÁ]+\s+[IV]+\s+(\d{4})", text) or re.search(
        r"trimestre\s+(?:de\s+)?(\d{4})", folded
    )
    return Quarter(int(year.group(1)), QUARTER_WORDS[word.group(1)]) if year else None


def _pair_from_header(header_text: str) -> tuple[Quarter, Quarter] | None:
    found = _QUARTER_HDR.findall(header_text)
    if len(found) < 2:
        return None
    return Quarter(int(found[0][1]), int(found[0][0])), Quarter(int(found[1][1]), int(found[1][0]))


def _strip_label(tokens: list[str], options: Iterable[tuple[str, ...]]) -> tuple[str, list[str]]:
    """Remove a leading known label (folded, uppercase compare); (label, rest)."""
    for option in options:
        k = len(option)
        if len(tokens) > k and tuple(fold(t).upper() for t in tokens[:k]) == option:
            return " ".join(option), tokens[k:]
    return "", tokens


def _classify(line: str) -> str:
    """'triple', 'numeric', 'malformed' or 'text' for an in-table line."""
    if _TRIPLE.search(line):
        return "triple"
    if _NUMERIC_ONLY.match(line):
        return "numeric"
    if _DECIMAL.search(line):
        return "malformed"
    return "text"


def _join(parts: list[str]) -> str:
    """Join wrapped lines; a hyphen glued to a word ('BOGOTA-' / 'CUNDINAMARCA') joins tight."""
    out = ""
    for part in (p for p in parts if p):
        out = out + part if re.search(r"\w-$", out) else (out + " " + part if out else part)
    return out.strip()


def _triples(line: str, pending: list[str]) -> list[tuple[str, tuple[str, str, str]]]:
    """Split a line into (name text, (v1, v2, pct)) rows; leftover text joins `pending`."""
    out: list[tuple[str, tuple[str, str, str]]] = []
    pos = 0
    for m in _TRIPLE.finditer(line):
        name = _join([*pending, line[pos : m.start()].strip()])
        pending.clear()
        pos = m.end()
        out.append((name, (m.group(1), m.group(2), m.group(3))))
    trailing = line[pos:].strip()
    if trailing:
        pending.append(trailing)
    return out


# --------------------------------------------------------------------------- Tabla 13


def parse_cu_mercado(text: str) -> TableParse[CuRow]:
    """Tabla 13: NT1 OR-ADD-mercado CU, both quarters of the bulletin."""
    rows: list[CuRow] = []
    unparsed: list[str] = []
    quarters: list[tuple[Quarter, Quarter]] = []
    pending: list[str] = []
    header: list[str] = []
    in_table = False
    add = ""

    def flush_header() -> None:
        if header:
            pair = _pair_from_header(" ".join(header))
            if pair is not None:
                quarters.append(pair)
            header.clear()

    for raw in text.splitlines():
        line = raw.strip()
        if "....." in line or not line:
            continue
        if re.match(r"^Tabla\s+13\.", line):
            in_table, add = True, ""
            pending.clear()
            continue
        if not in_table:
            continue
        if _PAGE_RE.match(line):
            pending.clear()
            continue
        if line.startswith(("*Nota", "Nota:", "Fuente:")):
            flush_header()
            in_table = False
            continue
        if re.match(r"^ADD\s+MERCADO", line):
            flush_header()
            pending.clear()
            header.append(line)
            continue
        if header and _HEADER_NOISE.match(line):
            header.append(line)
            continue
        kind = _classify(line)
        if kind == "triple":
            for name, (v1, v2, pc) in _triples(line, pending):
                label, rest = _strip_label(name.split(), _ADD_NAMES)
                add = label or add
                mercado = " ".join(rest)
                if not mercado:
                    unparsed.append(line)
                    continue
                rows.append(CuRow(add, mercado, present(num(v1)), present(num(v2)), pct(pc)))
        elif kind == "malformed":
            unparsed.append(line)
        elif kind == "text":
            pending.append(line)
    flush_header()
    return TableParse(rows, quarters, unparsed)


# --------------------------------------------------------------------------- Tablas 3-6


def _consume(rec: Comercializador, tokens: list[str]) -> None:
    for token in tokens:
        if rec.merc_started:
            rec.merc.append(token)
        elif token in _ESP_MARKERS:
            rec.razon.append(token)
            rec.merc_started = True
        elif rec.razon and any(c.islower() for c in token):
            rec.merc_started = True
            rec.merc.append(token)
        else:
            rec.razon.append(token)


def _sigla_split(tokens: list[str]) -> tuple[str, list[str]]:
    """Separate the SIGLA from the rest of "SIGLA RAZON SOCIAL mercado" (heuristic).

    1) the razon social usually repeats the sigla ("ENEL COLOMBIA ENEL COLOMBIA S.A.");
    2) known two-word siglas (EE PUTUMAYO, ASC INGENIERIA); 3) otherwise the first token.
    """
    for k in range(1, len(tokens) // 2 + 1):
        if [fold(t) for t in tokens[:k]] == [fold(t) for t in tokens[k : 2 * k]]:
            return " ".join(tokens[:k]), tokens[k:]
    for multi in _MULTIWORD_SIGLAS:
        if tuple(fold(t).upper() for t in tokens[: len(multi)]) == multi:
            return " ".join(tokens[: len(multi)]), tokens[len(multi) :]
    return tokens[0], tokens[1:]


def parse_comercializadores(text: str) -> TableParse[Comercializador]:
    """Tablas 3-6 -> comercializadores (id_empresa = SUI id_empresa, sigla, razon, mercados_raw)."""
    recs: list[Comercializador] = []
    unparsed: list[str] = []
    current: Comercializador | None = None
    in_table = False
    grupo = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or _PAGE_RE.match(line) or "....." in line:
            continue
        title = _TABLE_TITLE_RE.match(line)
        if title:
            in_table, grupo, current = True, int(title.group(1)) - 2, None
            continue
        if not in_table:
            continue
        if line.startswith("Fuente:"):
            in_table = False
            continue
        if line.startswith("N ID Empresa"):
            continue
        row = _ROW_RE.match(line)
        if row:
            tokens = (row.group(3) or "").split()
            if not tokens:
                unparsed.append(line)
                current = None
                continue
            sigla, rest = _sigla_split(tokens)
            current = Comercializador(row.group(2), sigla, grupo)
            recs.append(current)
            _consume(current, rest)
            continue
        n_only = _N_ONLY_RE.match(line)
        if n_only:
            line = n_only.group(2) or ""
        if current is None:
            unparsed.append(raw.strip())
        else:
            _consume(current, line.split())
    return TableParse(recs, [], unparsed)


def split_mercados(raw: str, vocabulary: set[tuple[str, ...]]) -> list[str]:
    """Greedy longest-match of known mercado names (folded token tuples) in wrapped text.

    Unknown stretches are kept verbatim as one entry; no fuzzy guessing.
    """
    tokens = raw.split()
    out: list[str] = []
    unknown: list[str] = []
    i = 0
    while i < len(tokens):
        for j in range(len(tokens), i, -1):
            if tuple(fold(t) for t in tokens[i:j]) in vocabulary:
                if unknown:
                    out.append(" ".join(unknown))
                    unknown = []
                out.append(" ".join(tokens[i:j]))
                i = j
                break
        else:
            unknown.append(tokens[i])
            i += 1
    if unknown:
        out.append(" ".join(unknown))
    return out


def vocabulary_of(names: Iterable[str]) -> set[tuple[str, ...]]:
    return {tuple(fold(n).split()) for n in names if n}


# --------------------------------------------------------------------------- Tablas 34-37


def _resolve_cv_name(
    tokens: list[str],
    current: str | None,
    siglas: list[tuple[str, tuple[str, ...]]],
    vocab: set[tuple[str, ...]],
) -> tuple[str | None, str]:
    """(sigla, mercado) from the wrapped text before a value triple ('' mercado = malformed)."""
    folded = tuple(fold(t) for t in tokens)
    for sigla, sig_tokens in siglas:  # longest first
        if folded[: len(sig_tokens)] == sig_tokens:
            return sigla, " ".join(tokens[len(sig_tokens) :])
    for i in range(len(tokens)):
        if folded[i:] in vocab:
            return (" ".join(tokens[:i]) or current), " ".join(tokens[i:])
    return current, " ".join(tokens)


def parse_cv(
    text: str, siglas: Iterable[str], mercados_vocabulary: set[tuple[str, ...]]
) -> TableParse[CvRow]:
    """Tablas 34-37: Cv (comercializacion) per sigla/mercado for both quarters."""
    sigla_list = sorted(
        ((s, tuple(fold(s).split())) for s in set(siglas)), key=lambda p: -len(p[1])
    )
    rows: list[CvRow] = []
    unparsed: list[str] = []
    quarters: list[tuple[Quarter, Quarter]] = []
    pending: list[str] = []
    in_table = False
    grupo = 0
    tipo: str | None = None
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if "....." in line or not line:
            continue
        title = _CV_TITLE_RE.match(line)
        if title:
            in_table, grupo, tipo, current = True, int(title.group(1)) - 3, None, None
            pending.clear()
            continue
        if not in_table:
            continue
        if _PAGE_RE.match(line):
            pending.clear()
            continue
        if line.startswith("Fuente:"):
            in_table = False
            continue
        if re.match(r"^(TIPO\s+)?SIGLA\s+MERCADO", line):
            pending.clear()
            pair = _pair_from_header(line)
            if pair is not None:
                quarters.append(pair)
            continue
        kind = _classify(line)
        if kind == "triple":
            for name, (v1, v2, pc) in _triples(line, pending):
                tokens = name.split()
                while tokens and fold(tokens[0]) in _TIPO_TOKENS:
                    label = fold(tokens.pop(0))
                    tipo = {"c-or": "C-OR", "c-puro": "C-PURO"}.get(label, tipo)
                    if label == "c-" and tokens and fold(tokens[0]) == "puro":
                        tipo = "C-PURO"
                sigla, mercado = _resolve_cv_name(tokens, current, sigla_list, mercados_vocabulary)
                if sigla is None or not mercado:
                    unparsed.append(line)
                    continue
                current = sigla
                rows.append(
                    CvRow(grupo, tipo, sigla, mercado, present(num(v1)), present(num(v2)), pct(pc))
                )
        elif kind == "malformed":
            unparsed.append(line)
        elif kind == "text":
            pending.append(line)
    return TableParse(rows, quarters, unparsed)
