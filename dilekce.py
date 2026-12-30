"""Dilekçe metni ve UYAP UDF (ZIP içinde content.xml) üretimi.

Kurallar: Times New Roman 12; başlıklar siyah, kalın, büyük harf; gövde iki yana
yaslı; sayfa sol 70 / sağ 50 / üst 60 / alt 50. Kararlar yalnızca doğrulanmış
(dogrulandi=True) olarak kabul edilir ve ayrı italik paragraf olarak yazılır.
Kişisel bilgiler koda gömülmez; her çağrıda parametre olarak alınır.
"""
from __future__ import annotations

import base64
import io
import re
import zipfile
from dataclasses import dataclass
from xml.sax.saxutils import escape as _xml_escape

FONT = "Times New Roman"
SIZE = 12
URL_RE = re.compile(r"https?://|documentId|imzala", re.IGNORECASE)
MAX_KARAR_PER_PARAGRAPH = 2


@dataclass
class Para:
    text: str
    kind: str = "govde"  # baslik | govde | karar

    @property
    def style(self) -> tuple[int, bool, bool]:
        """(hizalama, kalın, italik)"""
        if self.kind == "baslik":
            return 1, True, False  # ortalı, kalın
        if self.kind == "karar":
            return 3, False, True  # iki yana yaslı, italik
        return 3, False, False


def _karar_paragraph(k: dict) -> Para:
    for key in ("daire", "tarih", "esas", "karar", "alinti"):
        if not str(k.get(key, "")).strip():
            raise ValueError(f"Karar künyesinde eksik alan: {key}")
    if k.get("dogrulandi") is not True:
        raise ValueError(
            f"Doğrulanmamış karar dilekçeye alınamaz: {k['daire']} {k['esas']} E., {k['karar']} K."
        )
    if URL_RE.search(k["alinti"]) or URL_RE.search(k["daire"]):
        raise ValueError("Karar metninde bağlantı veya arşiv kimliği olamaz.")
    text = (f"{k['daire']} {k['tarih']} tarihli ve {k['esas']} E., {k['karar']} K. sayılı kararı: "
            f"\"{k['alinti'].strip()}\"")
    return Para(text, "karar")


def build_paragraphs(p: dict) -> list[Para]:
    required = ["mahkeme", "dosya_no", "taraflar", "konu", "aciklamalar", "deliller", "sonuc_istem", "tarih", "imza_adi"]
    for key in required:
        if not p.get(key):
            raise ValueError(f"Zorunlu alan eksik: {key}")
    out: list[Para] = []
    for line in p.get("antet", []):
        out.append(Para(str(line).strip(), "govde"))
    out.append(Para(str(p["mahkeme"]).strip().upper(), "baslik"))
    out.append(Para(f"DOSYA NO: {p['dosya_no']}", "govde"))
    out.append(Para("", "govde"))
    for line in p["taraflar"]:
        out.append(Para(str(line).strip(), "govde"))
    out.append(Para(f"KONU: {p['konu']}", "govde"))
    out.append(Para("AÇIKLAMALAR:", "baslik"))
    karar_by_gerekce: dict[int, list[dict]] = {}
    for k in p.get("kararlar", []):
        karar_by_gerekce.setdefault(int(k["gerekce_no"]), []).append(k)
    for idx, paragraph in enumerate(p["aciklamalar"], start=1):
        out.append(Para(f"{idx}- {str(paragraph).strip()}", "govde"))
        kararlar = karar_by_gerekce.get(idx, [])
        if len(kararlar) > MAX_KARAR_PER_PARAGRAPH:
            raise ValueError(f"{idx}. gerekçe paragrafında en fazla {MAX_KARAR_PER_PARAGRAPH} karar olabilir.")
        for k in kararlar:
            out.append(_karar_paragraph(k))
    out.append(Para("DELİLLER:", "baslik"))
    for idx, d in enumerate(p["deliller"], start=1):
        out.append(Para(f"{idx}- {str(d).strip()}", "govde"))
    if p.get("ekler"):
        out.append(Para("EKLER:", "baslik"))
        for idx, e in enumerate(p["ekler"], start=1):
            out.append(Para(f"EK-{idx:02d}: {str(e).strip()}", "govde"))
    if p.get("hukuki_dayanak"):
        out.append(Para("HUKUKİ DAYANAKLAR:", "baslik"))
        out.append(Para(str(p["hukuki_dayanak"]).strip(), "govde"))
    out.append(Para("SONUÇ VE İSTEM:", "baslik"))
    for idx, s in enumerate(p["sonuc_istem"], start=1):
        out.append(Para(f"{idx}- {str(s).strip()}", "govde"))
    out.append(Para(f"{p['tarih']}", "govde"))
    out.append(Para(str(p["imza_adi"]).strip(), "govde"))
    return out


def plain_text(paragraphs: list[Para]) -> str:
    return "\n".join(par.text for par in paragraphs)


def _content_xml(paragraphs: list[Para]) -> str:
    # Her paragraf sonunda \n; CDATA içinde ']]>' kaçırılır.
    body = "".join(par.text + "\n" for par in paragraphs)
    body = body.replace("]]>", "] ]>")
    elements = []
    offset = 0
    for par in paragraphs:
        align, bold, italic = par.style
        length = len(par.text) + 1 if par.text else 1
        attrs = f'startOffset="{offset}" length="{length}" family="{FONT}" size="{SIZE}"'
        if bold:
            attrs += ' bold="true"'
        if italic:
            attrs += ' italic="true"'
        elements.append(
            f'<paragraph Alignment="{align}" LineSpacing="0.0" SpaceAbove="2.0" SpaceBelow="4.0" '
            f'RightIndent="0.0" LeftIndent="0.0"><content {attrs} /></paragraph>'
        )
        offset += length
    return (
        '<?xml version="1.0" encoding="UTF-8" ?>\n'
        '<template format_id="1.8" >\n'
        f"<content><![CDATA[{body}]]></content>\n"
        '<properties><pageFormat mediaSizeName="1" leftMargin="70.0" rightMargin="50.0" '
        'topMargin="60.0" bottomMargin="50.0" paperOrientation="1" headerFOffset="20.0" footerFOffset="20.0" /></properties>\n'
        '<elements resolver="hvl-default" >\n' + "\n".join(elements) + "\n</elements>\n"
        f'<styles><style name="default" family="Dialog" size="{SIZE}" description="Geçerli" />'
        f'<style name="hvl-default" family="{FONT}" size="{SIZE}" description="Gövde" /></styles>\n'
        "</template>\n"
    )


def build_udf(paragraphs: list[Para]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.xml", _content_xml(paragraphs))
    return buffer.getvalue()


def build_petition(p: dict) -> dict:
    paragraphs = build_paragraphs(p)
    udf = build_udf(paragraphs)
    return {
        "dosya_adi": "dilekce.udf",
        "udf_base64": base64.b64encode(udf).decode("ascii"),
        "paragraf_sayisi": len(paragraphs),
        "duz_metin": plain_text(paragraphs),
        "uyari": "Karar künyeleri tam metinden doğrulanmış olmalıdır; UDF'yi UYAP'ta ilk kullanımda kontrol edin.",
    }
