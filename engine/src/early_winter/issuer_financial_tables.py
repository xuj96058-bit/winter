"""Select literal rows of earnings-release HTML alongside their table headers."""
from html.parser import HTMLParser
import re


_METRICS = (
    (r"cash.flow|cash.from.operat|現金流|現金轉化|现金流", r"(?:net )?(?:cash flows? from operat|cash (?:provided by|used in|from) operat|operating cash flow)"),
    (r"revenue|sales|收入|營收|营收", r"(?:total )?(?:net )?(?:revenues?|sales)(?:\s|$)"),
    (r"operating.income|operating.profit|營業利|營運利|营业利", r"(?:total )?(?:operating (?:income|profit|loss)|income from operations)"),
    (r"gross.profit|gross.margin|毛利", r"gross (?:profit|margin)"),
    (r"net.income|net.profit|淨利|净利", r"net (?:income|earnings|loss)"),
    (r"receivab|應收|应收", r"(?:accounts |trade )?receivables?"),
    (r"inventor|存貨|庫存|库存", r"inventor(?:y|ies)"),
    (r"diluted.eps|per.share|每股", r"(?:diluted (?:earnings|net income)|earnings per share.*diluted)"),
)
_PERIOD = re.compile(r"\b(?:months?|weeks?|years?|quarters?)\s+end(?:ed|ing)|\bas of\b|\bfiscal (?:year|quarter)\b", re.I)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_UNIT = re.compile(r"\b(?:thousands|millions|billions|per share|percentages)\b", re.I)


class _TableRows(HTMLParser):
    """Keep visible cell text and its physical column range within one table."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.depth = 0
        self.hidden = 0
        self.rows = self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "ix:hidden", "ix:header"):
            self.hidden += 1
        if self.hidden:
            return
        if tag == "table":
            self.depth += 1
            if self.depth == 1:
                self.rows, self.occupied, self.row_index = [], {}, 0
        elif self.depth == 1:
            if tag == "tr":
                self.row, self.column = [], 1
                self.row_index += 1
            elif tag in ("td", "th") and self.row is not None:
                attrs = dict(attrs)
                def extent(key):
                    raw = str(attrs.get(key, "1"))
                    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 3 and int(raw) > 0 else 1
                self.span = extent("colspan")
                while self.occupied.get(self.column, 0) >= self.row_index:
                    self.column += 1
                rowspan = extent("rowspan")
                if rowspan > 1:
                    for column in range(self.column, self.column + self.span):
                        self.occupied[column] = self.row_index + rowspan - 1
                self.cell = []
            elif tag in ("br", "p", "div") and self.cell is not None:
                self.cell.append(" ")

    def handle_data(self, data):
        if self.cell is not None and self.depth == 1 and not self.hidden:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "ix:hidden", "ix:header") and self.hidden:
            self.hidden -= 1
            return
        if self.hidden or not self.depth:
            return
        if self.depth == 1:
            if tag in ("td", "th") and self.cell is not None:
                value = " ".join("".join(self.cell).split())
                if value:
                    self.row.append((self.column, self.column + self.span - 1, value))
                self.column += self.span
                self.cell = None
            elif tag == "tr" and self.row is not None:
                if self.row:
                    self.rows.append(self.row)
                self.row = self.cell = None
            elif tag == "table" and self.rows:
                self.tables.append(self.rows)
        if tag == "table":
            self.depth -= 1


def _literal(row):
    # Keep positions: omitting empty or merged spreadsheet cells can silently
    # assign a number (or a percentage-change column) to the wrong period.
    return " | ".join(f"[{a if a == b else f'{a}-{b}'}] {value}" for a, b, value in row)


def issuer_financial_rows(html, query):
    targets = [re.compile(label, re.I) for words, label in _METRICS if re.search(words, query, re.I)]
    if not targets:
        return []
    parser = _TableRows()
    parser.feed(html)
    best = {}
    for rows in parser.tables:
        headings = []
        for row in rows:
            words = " ".join(v for _, _, v in row)
            label = row[0][2]
            numeric_row = any(t.match(label) for t in targets) and len(row) > 1
            if not numeric_row and (_PERIOD.search(words) or (_YEAR.search(label) and len(row) <= 16) or (_UNIT.search(words) and len(row) == 1)):
                if len(words) <= 230:
                    headings.append(row)
                continue
            if len(row) < 2 or not any(re.search(r"\d", v) for _, _, v in row[1:]):
                continue
            for target in targets:
                if not target.match(label) or not headings:
                    continue
                header = "\n".join(_literal(h) for h in headings[-5:])
                if not _YEAR.search(header):
                    continue
                text = header + "\n" + _literal(row)
                if len(text) > 1400:
                    continue
                score = (bool(_PERIOD.search(header)), bool(_UNIT.search(header)), len(row))
                if target.pattern not in best or score > best[target.pattern][0]:
                    best[target.pattern] = (score, text)
    return [best[t.pattern][1] for t in targets if t.pattern in best][:6]
