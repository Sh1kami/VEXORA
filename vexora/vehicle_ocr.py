"""Conservative vehicle panel OCR. Visible positional evidence only.

No vehicle identity, seller/lot identifiers, component-name guessing,
historical sales, appraisal, alerts or persistence. Each accepted field
requires two independent crops of the same visible pixels and two frames.
"""
from __future__ import annotations

import math
import re
from statistics import median

CONFIDENCE = 85
VEHICLE_MODES = {"vehicle_condition", "vehicle_tuning", "vehicle_prices"}
SECTIONS = {
    "technical": ("технический", "тюнинг"),
    "equipment": ("дополнительное", "оборудование"),
    "condition": ("состояние", "транспорта"),
}
SHAPES = {"technical": (4,), "equipment": (5, 1), "condition": (5, 5)}


def _score(value):
    try:
        x = float(value)
        return x if math.isfinite(x) and 0 <= x <= 100 else 0
    except (ValueError, TypeError):
        return 0


def _box(value, size):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(type(x) is not int for x in value):
        return None
    a,b,c,d = value
    if not (0 <= a < c <= size[0] and 0 <= b < d <= size[1]):
        return None
    return tuple(value)


def _words(lines, size):
    result = []
    for line in lines[:250]:
        if not isinstance(line, dict):
            continue
        words = line.get("words")
        if not isinstance(words, list):
            continue
        row = []
        for word in words[:40]:
            if not isinstance(word, dict):
                continue
            text, box = word.get("text"), _box(word.get("box"), size)
            if isinstance(text, str) and 0 < len(text) <= 100 and box:
                row.append({"text": text.strip(), "box": box, "confidence": _score(word.get("confidence"))})
        if row:
            result.append(sorted(row, key=lambda w: w["box"][0]))
    return result


def _join(words):
    return " ".join(word["text"] for word in words)


def _union(words):
    return (
        min(w["box"][0] for w in words), min(w["box"][1] for w in words),
        max(w["box"][2] for w in words), max(w["box"][3] for w in words),
    )


def _height(box):
    return box[3] - box[1]


def _center_y(box):
    return (box[1] + box[3]) / 2


def _lexical(word):
    return word.casefold().rstrip(":")


def _heading(rows, lexical):
    matches = []
    for row in rows:
        if tuple(_lexical(w["text"]) for w in row[:len(lexical)]) != tuple(lexical):
            continue
        words = row[:len(lexical)]
        confidence = min(w["confidence"] for w in words)
        if confidence >= CONFIDENCE:
            matches.append((_union(words), confidence, row[len(lexical):]))
    return matches[0] if len(matches) == 1 else None


def _clusters(values, coordinate, tolerance):
    groups = []
    for value in sorted(values, key=coordinate):
        if groups and abs(coordinate(value) - median(coordinate(w) for w in groups[-1])) <= tolerance:
            groups[-1].append(value)
        else:
            groups.append([value])
    return groups


def _percent(text):
    match = re.fullmatch(r"([0-9]{1,3})\s*%", text.strip())
    if match and 0 <= int(match.group(1)) <= 100:
        return int(match.group(1))
    return None


def _equipment(text):
    return {"да": True, "нет": False}.get(text.strip().casefold())


def _digit(text):
    return int(text) if re.fullmatch(r"[0-9]", text.strip()) else None


def _technical_candidates(row):
    recognized = []
    for index, word in enumerate(row):
        token = re.sub(r"\s+", "", word["text"].casefold())
        suffix = re.fullmatch(r"([0-9a-zа-яё]{0,2})(?:ур|yp)\.?", token)
        if not suffix:
            continue
        first = suffix.group(1)
        parts = [word]
        if not first and index:
            prior = row[index - 1]
            if re.fullmatch(r"[0-9ЗзТtIil]", prior["text"]) and 0 <= word["box"][0] - prior["box"][2] <= _height(word["box"]) * 1.5:
                parts.insert(0, prior)
                first = prior["text"]
        if len(first)!=1:
            continue
        # This suffix anchors the displayed level field. An OCR Cyrillic
        # letter resembling 3 is NOT interpreted as a digit here.
        recognized.append({"box": _union(parts), "value": _digit(first),
                           "confidence": min(w["confidence"] for w in parts), "unit_visible": True})
    return recognized


def condition_layout(lines, size):
    """Recognize only the demonstrated 4 / (5+1) / (5+5) panel layout.

    Column anchors come from high-confidence displayed values across both
    repeated five-column grids, never from guessed icon meanings. Missing
    values do not shift slots. Unsupported geometry fails closed.
    """
    rows = _words(lines, size)
    headers = {key: _heading(rows, labels) for key, labels in SECTIONS.items()}
    if any(v is None for v in headers.values()):
        return None
    ordered = [headers[k][0] for k in SECTIONS]
    if not (ordered[0][3] < ordered[1][1] and ordered[1][3] < ordered[2][1]):
        return None
    candidates = {key: [] for key in SECTIONS}
    for idx, key in enumerate(SECTIONS):
        top = ordered[idx][3]
        bottom = ordered[idx+1][1] if idx < 2 else size[1]
        for row in rows:
            if key == "technical":
                items = _technical_candidates(row)
            else:
                parser = _equipment if key == "equipment" else _percent
                items = [{"box":w["box"], "value":parser(w["text"]), "confidence":w["confidence"]}
                         for w in row if parser(w["text"]) is not None]
            candidates[key].extend(v for v in items if top <= v["box"][1] and v["box"][3] <= bottom)
    anchors = [v for key in ("equipment","condition") for v in candidates[key] if v["confidence"] >= CONFIDENCE]
    if len(anchors) < 5:
        return None
    h = median(_height(v["box"]) for v in anchors)
    if h < 10 or max(box[0] for box in ordered) - min(box[0] for box in ordered) > h:
        return None
    groups = _clusters(anchors, lambda q:q["box"][0], max(5, h*.55))
    if len(groups) != 5:
        return None
    cols = [median(v["box"][0] for v in g) for g in groups]
    gaps = [b-a for a,b in zip(cols, cols[1:])]
    gap = median(gaps)
    if not (h*3 <= gap <= h*15 and all(abs(g-gap) <= gap*.22 for g in gaps)):
        return None
    if not (0 < cols[0] - ordered[0][0] < gap*.7):
        return None
    sections = {}
    for key, shape in SHAPES.items():
        # Row geometry may use low-confidence text only as a spatial anchor;
        # no low-confidence word is used as a value.
        positioned = []
        for c in candidates[key]:
            distance, col = min((abs(c["box"][0]-x), i) for i,x in enumerate(cols))
            if distance <= h*.85:
                positioned.append({**c, "col": col})
        row_groups = _clusters(positioned, lambda q:_center_y(q["box"]), h*.85)
        if len(row_groups) != len(shape):
            sections[key] = None
            continue
        centers = [median(_center_y(q["box"]) for q in group) for group in row_groups]
        if len(centers)>1 and not h*2 <= centers[1]-centers[0] <= h*9:
            sections[key] = None
            continue
        mapped = {}
        malformed = False
        for row, group in enumerate(row_groups):
            for c in group:
                pos = (row,c["col"])
                if c["col"] >= shape[row] or pos in mapped:
                    malformed = True
                    break
                mapped[pos] = c
        sections[key] = None if malformed else {"centers":centers,"candidates":mapped,
                                                "heading_confidence":headers[key][1]}
    if all(v is None for v in sections.values()):
        return None
    return {"columns":cols,"gap":gap,"height":h,"sections":sections}


def _crop(image, box):
    rounded = tuple(round(x) for x in box)
    if not _box(rounded, image.size):
        return None
    im = image.crop(rounded)
    return im if im.width >= 8 and im.height >= 8 and im.width*im.height <= 500_000 else None


def _read_pair(crop, read, parser, mode="line", padding=12):
    from PIL import ImageOps, ImageStat
    if crop is None:
        return None
    stats = ImageStat.Stat(crop)
    if stats.extrema[0][1] - stats.extrema[0][0] < 20:
        return None
    gray = ImageOps.expand(crop, border=padding, fill=int(stats.median[0]))
    enhanced = ImageOps.expand(ImageOps.invert(ImageOps.autocontrast(crop)), border=padding, fill=255)
    readings = []
    for image in (gray, enhanced):
        rows = _words(read(image, mode), image.size)
        if len(rows) != 1:
            return None
        words = rows[0]
        parsed = parser(_join(words))
        confidence = min(w["confidence"] for w in words)
        if parsed is None or confidence < CONFIDENCE:
            return None
        readings.append((parsed, confidence))
    if readings[0][0] != readings[1][0]:
        return None
    return {"value":readings[0][0],"ocr_confidence":round(min(readings[0][1],readings[1][1]),2)}


def _unknown():
    return {"value":None,"ocr_confidence":None}


def _slot(row,col,value):
    return {"row":row+1,"column":col+1,"component_name":None,**(value or _unknown())}


def _condition_summary(sections):
    technical = [c for c in sections["technical"] if c["value"] is not None]
    equipment = [c for c in sections["equipment"] if c["value"] is not None]
    condition = [c for c in sections["condition"] if c["value"] is not None]
    values = [c["value"] for c in condition]
    return {
        "technical_known":len(technical), "equipment_known":len(equipment), "condition_known":len(condition),
        "equipment_yes":sum(c["value"] is True for c in equipment),
        "equipment_no":sum(c["value"] is False for c in equipment),
        "condition_min_percent":min(values) if values else None,
        "condition_max_percent":max(values) if values else None,
        "at_or_below_25_percent":[{"row":c["row"],"column":c["column"]} for c in condition if c["value"] <= 25],
    }


def _evidence(kind, **data):
    return {"kind":kind,"preview_only":True,"item_verified":False,"market_comparison_eligible":False,**data}


def recognize_condition(image, lines, read):
    layout = condition_layout(lines, image.size)
    if not layout:
        return None
    h,gap,cols = layout["height"],layout["gap"],layout["columns"]
    sections = {}
    for key,shape in SHAPES.items():
        section = layout["sections"][key]
        cells = []
        for row,ncols in enumerate(shape):
            for col in range(ncols):
                value = None
                if section:
                    ax,cy = cols[col], section["centers"][row]
                    original = section["candidates"].get((row,col))
                    if key == "technical":
                        # Explicit unit suffix in the original cell is
                        # mandatory. OCR only the numeric glyph, not the icon,
                        # and do not convert ambiguous З/Т into digits.
                        if original and original.get("unit_visible"):
                            crop = _crop(image,(ax-h*.25,cy-h*.9,ax+h*.63,cy+h*.85))
                            value = _read_pair(crop,read,_digit,"char",round(max(8,h*.3)))
                    else:
                        crop = _crop(image,(ax-h*.38,cy-h,ax+min(gap*.64,h*4.6),cy+h))
                        value = _read_pair(crop,read,_equipment if key=="equipment" else _percent,
                                           padding=round(max(8,h*.3)))
                    # An independently confident contradictory whole-panel
                    # reading invalidates the value rather than voting it away.
                    if value and original and original["confidence"] >= CONFIDENCE and original["value"] is not None and original["value"] != value["value"]:
                        value = None
                    if value:
                        value["ocr_confidence"] = min(value["ocr_confidence"],round(section["heading_confidence"],2))
                cells.append(_slot(row,col,value))
        sections[key] = cells
    if not any(c["value"] is not None for cells in sections.values() for c in cells):
        return None
    return _evidence("visible_vehicle_condition",sections=sections,summary=_condition_summary(sections))


def _count(text):
    return int(text) if re.fullmatch(r"(?:0|[1-9][0-9]{0,2})",text) else None


def _total_count(text):
    match = re.fullmatch(r"(0|[1-9][0-9]{0,2})\s*(?:деталь|детали|деталей)",text.casefold())
    return int(match.group(1)) if match else None


def _prefix(text):
    return text if re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{2,30}",text) else None


def _model_fragment(text):
    return text if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{1,30}(?:\.{2,3}|…)?",text) and re.search(r"[0-9]",text) else None


def _around(image, words, margin):
    if not words:
        return None
    x1,y1,x2,y2 = _union(words)
    return _crop(image,(x1-margin,y1-margin,x2+margin,y2+margin))


def recognize_tuning(image, lines, read):
    rows = _words(lines,image.size)
    title = _heading(rows,("доступный","тюнинг"))
    wheels = _heading(rows,("диски",))
    if not title or not wheels or title[0][3]>=wheels[0][1]:
        return None
    h = median((_height(title[0]),_height(wheels[0])))
    margin = max(6,h*.22)
    total = _read_pair(_around(image,title[2],margin),read,_total_count)
    count = _read_pair(_around(image,wheels[2],margin),read,_count)
    if total and count and count["value"] > total["value"]:
        return None
    prefix = fragment = None
    truncated = None
    if count and count["value"]==1:
        # Only the single demonstrably visible wheel-card label layout is
        # supported. Never return unrestricted OCR text as a model name.
        labels = [r for r in rows if len(r)>=2 and r[0]["box"][1]>wheels[0][3]
                  and _prefix(r[0]["text"]) and any(re.search(r"[0-9]",w["text"]) for w in r[1:])]
        if len(labels)==1:
            label=labels[0]
            prefix = _read_pair(_around(image,label[:1],margin*.65),read,_prefix)
            fragment = _read_pair(_around(image,label[1:],margin*.65),read,_model_fragment)
            # Ellipsis is a visibility limitation, never proof of completeness.
            if _join(label).endswith(("...","…","..")):
                truncated=True
    if not total and not count and not prefix:
        return None
    return _evidence("visible_vehicle_tuning",total_parts=total or _unknown(),wheel_parts=count or _unknown(),
                     visible_label_prefix=prefix or _unknown(),visible_model_fragment=fragment or _unknown(),
                     label_truncated=truncated,model_verified=False)


def _currency(text):
    # Strict displayed integer money with optional grouping spaces; not
    # a sale, median, repair or valuation estimate.
    match = re.fullmatch(r"\$\s*((?:[1-9][0-9]{0,2}(?: [0-9]{3})+)|(?:0|[1-9][0-9]{0,11}))",text)
    if not match:
        return None
    value=int(match.group(1).replace(" ",""))
    return value if 0 <= value <= 999_999_999_999 else None


def recognize_prices(image, lines, read):
    rows=_words(lines,image.size)
    scrap=_heading(rows,("цена","свалки"))
    ask=_heading(rows,("цена","за","лот"))
    if not scrap or not ask:
        return None
    sb,ab=scrap[0],ask[0]
    h=median((_height(sb),_height(ab)))
    if sb[2]>=ab[0] or abs(_center_y(sb)-_center_y(ab))>h:
        return None
    heading_bottom=max(sb[3],ab[3])
    # Only a tightly calibrated single lot row below both visible headings.
    # Reject larger/multi-row selections rather than guessing which lot.
    if not h*2 <= image.height-heading_bottom <= h*6.5:
        return None
    y1=heading_bottom+h*1.2
    y2=min(image.height-h*.5,y1+h*3.5)
    def price(box):
        region=_crop(image,(max(0,box[0]-h*.75),y1,min(image.width,box[2]+h*1.5),y2))
        return _read_pair(region,read,_currency)
    s,a = price(sb),price(ab)
    if not s and not a:
        return None
    return _evidence("visible_vehicle_prices",scrap_price=s or _unknown(),lot_ask=a or _unknown(),
                     price_basis="visible_lot_ask_and_scrap_not_sales")


def recognize_vehicle(image, lines, read, mode):
    if image.mode!="L" or image.width*image.height > 3_000_000:
        return None
    return {"vehicle_condition":recognize_condition,"vehicle_tuning":recognize_tuning,
            "vehicle_prices":recognize_prices}[mode](image,lines,read)


def _agreed(left,right,valid=lambda v:True):
    if not isinstance(left,dict) or not isinstance(right,dict):
        return _unknown()
    lv,rv=left.get("value"),right.get("value")
    if lv is None or type(lv) != type(rv) or lv != rv or not valid(lv):
        return _unknown()
    confidence=min(_score(left.get("ocr_confidence")),_score(right.get("ocr_confidence")))
    if confidence < CONFIDENCE:
        return _unknown()
    return {"value":lv,"ocr_confidence":round(confidence,2)}


def merge_vehicle_evidence(previous,current):
    """Only agreed fields from two frames; never associate a vehicle ID."""
    if not isinstance(previous,dict) or not isinstance(current,dict) or previous.get("kind") != current.get("kind"):
        return None
    kind=current.get("kind")
    if kind=="visible_vehicle_condition":
        sections={}
        for key,shape in SHAPES.items():
            a,b=previous.get("sections",{}).get(key,[]),current.get("sections",{}).get(key,[])
            expected=[(row,col) for row,n in enumerate(shape) for col in range(n)]
            if len(a)!=len(expected) or len(b)!=len(expected):
                return None
            cells=[]
            for (row,col),left,right in zip(expected,a,b):
                if not isinstance(left,dict) or not isinstance(right,dict) or (left.get("row"),left.get("column"))!=(row+1,col+1) or (right.get("row"),right.get("column"))!=(row+1,col+1):
                    return None
                valid = (lambda v:type(v) is bool) if key=="equipment" else ((lambda v:type(v) is int and 0<=v<=9) if key=="technical" else (lambda v:type(v) is int and 0<=v<=100))
                cells.append(_slot(row,col,_agreed(left,right,valid)))
            sections[key]=cells
        if not any(c["value"] is not None for cells in sections.values() for c in cells):
            return None
        return _evidence(kind,sections=sections,summary=_condition_summary(sections),confirmed_frames=2)
    if kind=="visible_vehicle_tuning":
        checks={"total_parts":lambda v:type(v) is int and 0<=v<=999,"wheel_parts":lambda v:type(v) is int and 0<=v<=999,
                "visible_label_prefix":lambda v:isinstance(v,str) and _prefix(v) is not None,
                "visible_model_fragment":lambda v:isinstance(v,str) and _model_fragment(v) is not None}
        fields={k:_agreed(previous.get(k),current.get(k),check) for k,check in checks.items()}
        if not any(v["value"] is not None for v in fields.values()):
            return None
        return _evidence(kind,**fields,label_truncated=True if previous.get("label_truncated") is True and current.get("label_truncated") is True else None,
                         model_verified=False,confirmed_frames=2)
    if kind=="visible_vehicle_prices":
        fields={k:_agreed(previous.get(k),current.get(k),lambda v:type(v) is int and 0<=v<=999_999_999_999) for k in ("scrap_price","lot_ask")}
        if not any(v["value"] is not None for v in fields.values()):
            return None
        return _evidence(kind,**fields,price_basis="visible_lot_ask_and_scrap_not_sales",confirmed_frames=2)
    return None
