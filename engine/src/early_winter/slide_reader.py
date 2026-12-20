"""Read slide evidence locally. Never launch Office, extract files, or fetch links."""
from io import BytesIO
from math import atan2, cos, sin
from pathlib import PurePosixPath
from struct import error as StructError
from urllib.parse import unquote
from xml.etree import ElementTree as ET
import zipfile
import zlib

from memory_training.knowledge_images import MAX_IMAGE_BYTES, MAX_IMAGES, validate_images
from memory_training.knowledge_import import MAX_FILE_BYTES, MAX_EXPANDED_BYTES, MAX_TEXT_CHARS


_RASTER = {".jpg", ".jpeg", ".png", ".webp"}
IMAGE_TEXT_LAYERS = True
_MAX_XML = 4 * 1024 * 1024
_MAX_SLIDES = 2000
_MAX_PIXELS = 180_000_000
_EXTERNAL = "外部或無效連結已略過，未連線下載。"
_DRAWING = "投影片含圖形或連線，內嵌原圖不含這些疊加標記。"


def _name(node):
    return node.tag.rsplit("}", 1)[-1]


def _rid(node, key="id"):
    # p:sldId has both a numeric id and an r:id relationship.
    return next((value for k, value in node.attrib.items() if k.endswith("}" + key)), "")


def _path(owner, target):
    """Resolve a package URI against its owning part, without filesystem access."""
    target = unquote(target)
    if (not target or target.startswith("//") or any(c in target for c in "\\:#?\x00")
            or len(target) > 1024):
        return None
    parts = [] if target.startswith("/") else list(PurePosixPath(owner).parent.parts)
    for name in target.split("/"):
        if name == "..":
            if not parts:
                return None
            parts.pop()
        elif name and name != ".":
            parts.append(name)
    return "/".join(parts)


class _Package:
    def __init__(self, archive):
        self.archive = archive
        entries = archive.infolist()
        if len(entries) > 10000 or sum(i.file_size for i in entries) > MAX_EXPANDED_BYTES:
            raise ValueError("簡報解壓後超過 60 MiB 或包含過多檔案，請拆分簡報。")
        self.files = {e.filename for e in entries}
        if (len(self.files) != len(entries)
                or any(i.flag_bits & 1 or i.compress_type not in (0, 8)
                       or i.orig_filename != i.filename or i.filename.startswith("/")
                       or "\\" in i.filename or ".." in i.filename.split("/")
                       or i.filename.lower().endswith("/vbaproject.bin") for i in entries)):
            raise ValueError("簡報包含加密、巨集、重複或不支援的檔案。")
        self.xml_bytes = self.pixels = self.preview_bytes = self.preview_pixels = 0
        self.images = {}

    def xml(self, name):
        if not name or name not in self.files:
            raise ValueError("PPTX 缺少必要的投影片或索引。")
        size = self.archive.getinfo(name).file_size
        self.xml_bytes += size
        if size > _MAX_XML or self.xml_bytes > MAX_EXPANDED_BYTES * 2:
            raise ValueError("簡報的 XML 內容過大，請拆分簡報。")
        raw = self.archive.read(name)
        doc = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        if "\x00" in doc or "<!DOCTYPE" in doc.upper() or "<!ENTITY" in doc.upper():
            raise ValueError("不接受內含 DTD 或實體宣告的簡報。")
        depth = nodes = 0
        parser = ET.iterparse(BytesIO(doc.encode("utf-8")), events=("start", "end"),
                              parser=ET.XMLParser(encoding="utf-8"))
        for event, _ in parser:
            if event == "start":
                depth += 1
                nodes += 1
                if depth > 96 or nodes > 100_000:
                    raise ValueError("投影片結構過於複雜。")
            else:
                depth -= 1
        return parser.root

    def rels(self, owner):
        part = PurePosixPath(owner)
        name = str(part.parent / "_rels" / (part.name + ".rels"))
        links = {}
        if name in self.files:
            for item in self.xml(name).findall("{*}Relationship"):
                ident = item.get("Id")
                if not ident or ident in links:
                    raise ValueError("簡報的關聯索引無效。")
                path = None
                if item.get("TargetMode", "Internal").lower() == "internal":
                    path = _path(owner, item.get("Target", ""))
                links[ident] = (item.get("Type", "").split("/")[-1], path)
        return links

    def image(self, target):
        if target not in self.images:
            self.images[target] = None
            if len(self.images) > 256 or self.pixels >= _MAX_PIXELS:
                return None
            raw = self.archive.read(target)
            try:
                item = {"filename": PurePosixPath(target).name, "data": raw}
                meta = validate_images([item])[0]
                self.pixels += meta["width"] * meta["height"]
                self.images[target] = item
            except (ValueError, OSError, SyntaxError, OverflowError, StructError):
                pass
        return self.images[target]


def _text(root):
    out = []
    for p in root.iterfind(".//{*}p"):
        line = "".join((el.text or "") if _name(el) == "t" else "\n"
                       for el in p.iter() if _name(el) in ("t", "br")).strip()
        if line:
            out.append(line)
    return "\n".join(out)


def _chart(chart):
    # Use cached values only. Never access an embedded workbook or external data.
    labels = [_text(chart)]
    fields = {"tx": "系列", "cat": "類別", "val": "數值", "xVal": "X", "yVal": "Y",
              "bubbleSize": "大小"}
    for series in chart.iterfind(".//{*}ser"):
        for item in series:
            if _name(item) not in fields:
                continue
            values = []
            for pt in item.iterfind(".//{*}pt"):
                value = pt.findtext("{*}v", "")
                values.append(f"[{pt.get('idx', '?')}] {value}")
            content = " | ".join(values) if values else item.findtext("{*}v", "")
            if content:
                labels.append(fields[_name(item)] + "  " + content)
    return "\n".join(filter(None, labels))


def _notes(root):
    lines = []
    for shape in root.iterfind(".//{*}sp"):
        ph = shape.find(".//{*}ph")
        if ph is not None and ph.get("type") in ("sldNum", "dt", "hdr", "ftr", "sldImg"):
            continue
        if text := _text(shape):
            lines.append(text)
    return "\n".join(lines)


def _geometry(tree, transform):
    """Resolve group offsets and child coordinate systems for simple, unrotated objects."""
    dx, dy, sx, sy = transform
    for node in tree:
        group = _name(node) == "grpSp"
        tx = node.find("{*}grpSpPr/{*}xfrm" if group else "{*}spPr/{*}xfrm")
        if tx is None or tx.get("rot", "0") != "0":
            continue
        offset, extent = tx.find("{*}off"), tx.find("{*}ext")
        if offset is None or extent is None:
            continue
        x, y = dx + sx * int(offset.get("x", "0")), dy + sy * int(offset.get("y", "0"))
        w, h = sx * int(extent.get("cx", "0")), sy * int(extent.get("cy", "0"))
        if not (0 <= w <= 4096 and 0 <= h <= 4096 and -4096 < x < 4096 and -4096 < y < 4096):
            continue
        if group:
            orig, span = tx.find("{*}chOff"), tx.find("{*}chExt")
            if orig is None or span is None:
                continue
            gx, gy = w / int(span.get("cx", "0")), h / int(span.get("cy", "0"))
            yield from _geometry(node, (x - int(orig.get("x", "0")) * gx, y - int(orig.get("y", "0")) * gy, gx, gy))
        else:
            yield node, tx, (round(x), round(y), round(x + w), round(y + h))


def _preview(pkg, slide, size, links, images, page):
    """Optional diagram overlay, never a replacement for the original raster evidence."""
    tree = slide.find("{*}cSld/{*}spTree")
    if tree is None or size is None:
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
        cx, cy = int(size.get("cx", "0")), int(size.get("cy", "0"))
        if min(cx, cy) <= 0:
            return None
        scale = 1280 / max(cx, cy)
        width, height = max(1, round(cx * scale)), max(1, round(cy * scale))
        canvas = Image.new("RGB", (width, height + 25), "white")
        draw = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.truetype("msjh.ttc", 16)
        except OSError:
            font = ImageFont.load_default()
        rendered, pictures = False, 0
        for index, (shape, tx, box) in enumerate(_geometry(tree, (0, 0, scale, scale))):
            if index >= 400:
                return None
            x, y, right, bottom = box
            if _name(shape) == "pic":
                blip = shape.find("{*}blipFill/{*}blip")
                target = links.get(_rid(blip, "embed"), ("", None))[1] if blip is not None else None
                if (target in images and pictures < MAX_IMAGES and right > x and bottom > y
                        and right - x <= 1600 and bottom - y <= 1600):
                    with Image.open(BytesIO(images[target]["data"])) as img:
                        pkg.preview_pixels += img.width * img.height
                        if pkg.preview_pixels > _MAX_PIXELS:
                            return None
                        thumb = img.resize((right - x, bottom - y), Image.Resampling.BILINEAR).convert("RGBA")
                        canvas.paste(thumb, (x, y), thumb)
                    pictures += 1
                continue
            geom = shape.find("{*}spPr/{*}prstGeom")
            preset = geom.get("prst") if geom is not None else ""
            line = shape.find("{*}spPr/{*}ln")
            rgb = shape.find("{*}spPr/{*}ln/{*}solidFill/{*}srgbClr")
            color = "#" + rgb.get("val", "") if rgb is not None else "#245788"
            if preset in ("line", "straightConnector1", "rightArrow", "leftArrow", "upArrow", "downArrow") or (
                    not preset and _name(shape) == "cxnSp"):
                if preset in ("rightArrow", "leftArrow"):
                    y = bottom = (y + bottom) // 2
                if preset in ("upArrow", "downArrow"):
                    x = right = (x + right) // 2
                if tx.get("flipH") in ("1", "true"):
                    x, right = right, x
                if tx.get("flipV") in ("1", "true"):
                    y, bottom = bottom, y
                draw.line((x, y, right, bottom), fill=color, width=3)
                for end, arrow, a, b, c, d in (
                        ("headEnd", ("leftArrow", "upArrow"), x, y, right, bottom),
                        ("tailEnd", ("rightArrow", "downArrow"), right, bottom, x, y)):
                    tip = line.find("{*}" + end) if line is not None else None
                    if preset in arrow or (tip is not None and tip.get("type", "none") != "none"):
                        angle = atan2(d - b, c - a)
                        draw.polygon([(a, b)] + [(a + 13 * cos(t), b + 13 * sin(t))
                                                 for t in (angle - .4, angle + .4)], fill=color)
                rendered = True
            elif preset in ("ellipse", "rect", "roundRect") and line is not None:
                outline = draw.ellipse if preset == "ellipse" else draw.rectangle
                outline(box, outline=color, width=2)
                rendered = True
            label = _text(shape)
            if 0 < len(label) <= 48:
                draw.text((box[0], box[1]), label, font=font, fill="#172a40")
        if rendered:
            draw.rectangle((0, height, width, height + 25), fill="#132c4b")
            draw.text((6, height + 5), f"Slide {page} | Approximate diagram only", fill="white")
            buf = BytesIO()
            canvas.save(buf, format="PNG")
            return {"filename": f"slide-{page}-approx.png", "data": buf.getvalue()}
    except (ImportError, OSError, ValueError, OverflowError, ZeroDivisionError):
        # Bad optional geometry should never hide legible text or original images.
        return None
    return None


def _read_page(pkg, path, page, text_only, slide_size, preview):
    slide = pkg.xml(path)
    if _name(slide) != "sld":
        raise ValueError("投影片索引未指向有效的投影片。")
    links = pkg.rels(path)
    lines, warnings, candidates, charts = [], {}, {}, set()
    drawings = False
    if slide.get("show") in ("0", "false"):
        warnings["這是隱藏投影片。"] = None
    for node in slide.iter():
        kind = _name(node)
        if kind == "sp":
            body = node.find("{*}txBody")
            if body is not None and (content := _text(body)):
                lines.append(content)
            shape = node.find("{*}spPr/{*}prstGeom")
            drawings |= (shape is not None and (shape.get("prst") != "rect"
                         or node.find("{*}spPr/{*}ln/{*}solidFill") is not None)
                         or node.find("{*}spPr/{*}custGeom") is not None)
        elif kind == "cxnSp":
            drawings = True
        elif kind == "tbl":
            rows = [" | ".join(_text(cell).replace("\n", " ") for cell in row.findall("{*}tc"))
                    for row in node.findall("{*}tr")]
            if rows:
                lines.append("【表格】\n" + "\n".join(rows))
        elif kind == "chart":
            typ, target = links.get(_rid(node), ("", None))
            if typ == "chart" and target in pkg.files:
                if target in charts:
                    continue
                charts.add(target)
                content = _chart(pkg.xml(target))
                if content:
                    lines.append("【圖表快取資料】\n" + content)
                warnings["圖表僅擷取現有標籤及快取值，未重建圖形。"] = None
            else:
                warnings["圖表未能讀取，已略過。"] = None
        elif kind == "blip":
            typ, target = links.get(_rid(node, "embed"), ("", None))
            if typ != "image" or target not in pkg.files:
                warnings[_EXTERNAL] = None
            elif PurePosixPath(target).suffix.lower() not in _RASTER:
                warnings["向量圖或其他不支援的圖片已略過，請另附 PNG 截圖。"] = None
            elif pkg.archive.getinfo(target).file_size > MAX_IMAGE_BYTES:
                warnings["已略過超過 10 MiB 的內嵌圖片。"] = None
            else:
                candidates[target] = None
        elif kind == "srcRect" and any(value != "0" for value in node.attrib.values()):
            warnings["原圖可能包含投影片已裁切的區域，請核對實際顯示範圍。"] = None
        elif kind in ("oleObj", "relIds", "contentPart"):
            warnings["嵌入物件或 SmartArt 未展開，請對照原始投影片。"] = None
    for typ, target in links.values():
        if typ == "notesSlide":
            if target in pkg.files and (notes := _notes(pkg.xml(target))):
                lines.append("【講者備註】\n" + notes)
            elif target not in pkg.files:
                warnings["講者備註無法讀取。"] = None
            break
    if drawings:
        warnings[_DRAWING] = None
    images = {}
    if not text_only:
        if len(candidates) > MAX_IMAGES:
            warnings[f"每頁最多擷取前 {MAX_IMAGES} 張內嵌圖片。"] = None
        for target in list(candidates)[:MAX_IMAGES]:
            image = pkg.image(target)
            if image is None:
                warnings["部分圖片無法驗證或超過本次解析上限，請縮小頁碼範圍。"] = None
            else:
                images[target] = image
    if not lines and not (images or (text_only and candidates)):
        warnings["此頁未能提取文字或原圖，請核對投影片內容。"] = None
    layout = None
    if (not text_only and preview and drawings and pkg.preview_bytes < 8 * 1024 * 1024):
        layout = _preview(pkg, slide, slide_size, links, images, page)
        if layout:
            pkg.preview_bytes += len(layout["data"])
            warnings["另附近似示意圖，僅供核對位置，不能據此量度數值。"] = None
    return dict(page=page, text="\n".join(lines), images=list(images.values()), warnings=list(warnings),
                image_count=len(candidates) if text_only else len(images), has_drawings=drawings, preview=layout)


def read_slides(data: bytes, pages=None, *, text_only=False):
    """Return selected 1-based pages in deck order; text_only never decodes images."""
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_FILE_BYTES:
        raise ValueError("簡報須為非空的 PPTX，大小不超過 20 MiB。")
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            pkg = _Package(archive)
            owner = "ppt/presentation.xml"
            root = pkg.xml(owner)
            slides = root.findall("{*}sldIdLst/{*}sldId")
            if _name(root) != "presentation" or not 1 <= len(slides) <= _MAX_SLIDES:
                raise ValueError(f"簡報須包含 1 至 {_MAX_SLIDES} 頁。")
            selected = None if pages is None else set(pages)
            if selected is not None and any(type(n) is not int or not 1 <= n <= len(slides) for n in selected):
                raise ValueError(f"投影片頁碼超出範圍，共 {len(slides)} 頁。")
            links = pkg.rels(owner)
            size = root.find("{*}sldSz")
            result, used, length = [], set(), 0
            for page, item in enumerate(slides, 1):
                kind, path = links.get(_rid(item), ("", None))
                if kind != "slide" or path not in pkg.files or path in used:
                    raise ValueError("簡報的投影片索引缺失或重複。")
                used.add(path)
                if selected is not None and page not in selected:
                    continue
                row = _read_page(pkg, path, page, text_only, size, len(result) < MAX_IMAGES)
                length += len(row["text"])
                if length > MAX_TEXT_CHARS:
                    raise ValueError("簡報文字超過四百萬字元，請拆分簡報。")
                result.append(row)
            return result
    except (zipfile.BadZipFile, ET.ParseError, UnicodeError, RuntimeError, EOFError,
            zlib.error, OSError, OverflowError, LookupError, StructError):
        raise ValueError("無法讀取簡報，請確認為未加密且完整的 .pptx 檔案。") from None
