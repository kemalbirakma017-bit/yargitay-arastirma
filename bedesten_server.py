"""
UYAP Mevzuat ve İçtihat / Bedesten üzerinden Yargıtay karar araştırması.
FastMCP Cloud entrypoint: bedesten_server.py:mcp
"""
from __future__ import annotations

import asyncio
import base64
import os
import re
from datetime import datetime
from typing import Any

import httpx

from dilekce import build_petition
from bs4 import BeautifulSoup
from fastmcp import FastMCP

SEARCH_URL = "https://bedesten.adalet.gov.tr/emsal-karar"
PUBLIC_DECISION_URL = "https://mevzuat.adalet.gov.tr/ictihat"
MIN_INTERVAL = max(0.0, float(os.getenv("YARGITAY_MIN_INTERVAL", "2.0")))
TIMEOUT = httpx.Timeout(15.0, connect=10.0)
HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json; charset=UTF-8",
    "User-Agent": "UYAP-Yargitay-MCP/2.2 (decision research client)",
    "AdaletApplicationName": "UyapMevzuat",
    "Origin": "https://mevzuat.adalet.gov.tr",
    "Referer": "https://mevzuat.adalet.gov.tr/",
}

mcp = FastMCP(
    name="UYAP Mevzuat ve İçtihat - Yargıtay Bedesten",
    instructions=(
        "Yalnızca Adalet Bakanlığı UYAP Mevzuat ve İçtihat Bedesten kaynağında "
        "arama yapar. Hukuki içtihat araştırmasında önce Hukuk Genel Kurulu ve "
        "Ceza Genel Kurulu, ardından ilgili Yargıtay dairesi araştırılmalıdır. "
        "Her bulunan kararın tam metnini getirmeyi dene. Tam metin alınamazsa "
        "bunu açıkça belirt; karar içeriği veya künye uydurma. Tarih ve esas/"
        "karar numaralarını kaynak yanıtından aktar."
    ),
)

UNIT_CODES: dict[str, int] = {
    "HGK": 1011520, "CGK": 1011518,
    "H1": 1010563, "H2": 1010564, "H3": 1010565, "H4": 1010566,
    "H5": 1010567, "H6": 1010568, "H7": 1010569, "H8": 1010570,
    "H9": 1010571, "H10": 1010572, "H11": 1010573, "H12": 1010574,
    "H13": 1010575, "H14": 1010576, "H15": 1010577, "H16": 1010578,
    "H17": 1010579, "H18": 1010580, "H19": 1010581, "H20": 1010582,
    "H21": 1010583, "H22": 1033913, "H23": 1033925,
    "C1": 1010584, "C2": 1010585, "C3": 1010586, "C4": 1010587,
    "C5": 1010588, "C6": 1010589, "C7": 1010590, "C8": 1010591,
    "C9": 1010592, "C10": 1010593, "C11": 1010594, "C12": 1033937,
    "C13": 1033949, "C14": 1033961, "C15": 1033973, "C16": 1042778,
    "C17": 1042779, "C18": 1042780, "C19": 1042781, "C20": 1042782,
    "C21": 1042783, "C22": 1042784, "C23": 1042785,
}
UNIT_LABELS = {"HGK": "Hukuk Genel Kurulu", "CGK": "Ceza Genel Kurulu"}
DAIRELER = [
    "Hukuk Genel Kurulu", "Ceza Genel Kurulu",
    *[f"{i}. Hukuk Dairesi" for i in range(1, 24)],
    *[f"{i}. Ceza Dairesi" for i in range(1, 24)],
]

# UYAP Mevzuat web arayüzünün searchDocuments itemTypeList değerleri.
KARAR_TURLERI: dict[str, str] = {
    "Yargıtay Kararı": "YARGITAYKARARI",
    "Danıştay Kararı": "DANISTAYKARAR",
    "Yerel Hukuk Mahkemesi Kararı": "YERELHUKUK",
    "İstinaf Hukuk Mahkemesi Kararı": "ISTINAFHUKUK",
    "Kanun Yararına Bozma Kararları": "KYB",
}

_client: httpx.AsyncClient | None = None
_client_lock = asyncio.Lock()
_throttle_lock = asyncio.Lock()
_last_request = 0.0
_doc_cache: dict[str, str] = {}
_CACHE_MAX = 300


async def _get_client() -> httpx.AsyncClient:
    global _client
    async with _client_lock:
        if _client is None or _client.is_closed:
            _client = httpx.AsyncClient(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
        return _client


async def _pace() -> None:
    global _last_request
    async with _throttle_lock:
        now = asyncio.get_running_loop().time()
        wait = MIN_INTERVAL - (now - _last_request)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request = asyncio.get_running_loop().time()


async def _post(path: str, data: dict[str, Any], *, paging: bool = False,
                timeout: float | None = None) -> dict[str, Any]:
    await _pace()
    client = await _get_client()
    body: dict[str, Any] = {"data": data, "applicationName": "UyapMevzuat"}
    if paging:
        body["paging"] = True
    try:
        response = await client.post(
            f"{SEARCH_URL}{path}", json=body,
            timeout=timeout if timeout is not None else TIMEOUT,
        )
    except httpx.TimeoutException as exc:
        raise RuntimeError(f"Bedesten {path} isteği zaman aşımına uğradı.") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Bedesten bağlantı hatası: {exc}") from exc

    if response.status_code == 429:
        raise RuntimeError("Bedesten erişim sınırı (HTTP 429). Bir süre bekleyip yeniden deneyin.")
    if not response.is_success:
        raise RuntimeError(f"Bedesten HTTP {response.status_code}: {response.text[:300]}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError(f"Bedesten JSON yerine farklı yanıt verdi: {response.text[:300]}") from exc
    metadata = payload.get("metadata") or {}
    if metadata.get("FMTY") == "ERROR":
        raise RuntimeError(f"Bedesten: {metadata.get('FMTE') or 'bilinmeyen hata'}")
    data_out = payload.get("data") or {}
    if not isinstance(data_out, dict):
        raise RuntimeError("Bedesten yanıtının data alanı beklenen biçimde değil.")
    return data_out


def _clean_phrase(value: str) -> str:
    phrase = str(value or "").strip()
    phrase = re.sub(r"[^\w\s\"'()+\-]", " ", phrase, flags=re.UNICODE)
    return " ".join(phrase.split())


def _unit_filter(value: str) -> tuple[str, str]:
    raw = (value or "").strip()
    if not raw:
        return "", ""
    if raw.casefold() == "hukuk genel kurulu".casefold():
        code = "HGK"
    elif raw.casefold() == "ceza genel kurulu".casefold():
        code = "CGK"
    else:
        hm = re.fullmatch(r"(\d+)\.\s*Hukuk Dairesi", raw, flags=re.IGNORECASE)
        cm = re.fullmatch(r"(\d+)\.\s*Ceza Dairesi", raw, flags=re.IGNORECASE)
        code = f"H{hm.group(1)}" if hm else f"C{cm.group(1)}" if cm else raw.upper()
    if code not in UNIT_CODES:
        raise ValueError("Tanınmayan daire/kurul. HGK, CGK, 1-23. Hukuk veya 1-23. Ceza Dairesi kullanın.")
    label = UNIT_LABELS.get(code)
    if not label:
        label = f"{int(code[1:])}. {'Hukuk' if code.startswith('H') else 'Ceza'} Dairesi"
    return code, label


def _number(value: str, label: str) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    if not re.fullmatch(r"\d+", str(value).strip()):
        raise ValueError(f"{label} sayısal olmalıdır.")
    return int(value)


def _date_value(value: str, end: bool = False) -> str | None:
    if not value:
        return None
    value = str(value).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Tarihler YYYY-AA-GG biçiminde olmalıdır.")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("Geçersiz takvim tarihi. Tarih YYYY-AA-GG biçiminde ve gerçek bir tarih olmalıdır.") from exc
    return value + ("T23:59:59.999Z" if end else "T00:00:00.000Z")


def _base_query(args: dict[str, Any]) -> dict[str, Any]:
    phrase = _clean_phrase(args.get("aranan_kelime", ""))
    if not phrase:
        raise ValueError("Aranacak kelime/ifade boş olamaz.")
    karar_turu = str(args.get("karar_turu") or "Yargıtay Kararı").strip()
    item_type = KARAR_TURLERI.get(karar_turu)
    if item_type is None:
        raise ValueError(
            "Tanınmayan karar_turu. Şunlardan birini kullanın: "
            + ", ".join(KARAR_TURLERI)
        )
    if karar_turu != "Yargıtay Kararı" and str(args.get("daire") or "").strip():
        raise ValueError("daire filtresi yalnızca Yargıtay Kararı aramalarında kullanılabilir.")
    siralama = str(args.get("siralama") or "alaka").strip()
    if siralama not in {"alaka", "tarih_yeniden_eskiye"}:
        raise ValueError("siralama 'alaka' veya 'tarih_yeniden_eskiye' olmalıdır.")

    base: dict[str, Any] = {
        "phrase": phrase,
        "itemTypeList": [item_type],
    }
    # Bedesten'in varsayılan alaka sıralamasını koru; tarih seçilirse
    # sıralama alanlarını açıkça gönder.
    if siralama == "tarih_yeniden_eskiye":
        base["sortFields"] = ["KARAR_TARIHI"]
        base["sortDirection"] = "desc"

    _, unit_label = _unit_filter(str(args.get("daire") or ""))
    if unit_label:
        # Bedesten must narrow results before paging; local post-filtering can miss
        # sparse units such as the Criminal General Assembly.
        base["birimAdi"] = unit_label
    for key, field, label in (
        ("esas_yil", "esasNoYil", "Esas yılı"),
        ("karar_yil", "kararNoYil", "Karar yılı"),
    ):
        n = _number(args.get(key), label)
        if n is not None:
            base[field] = n

    ei = _number(args.get("esas_ilk_sira_no"), "Esas sıra numarası")
    es = _number(args.get("esas_son_sira_no"), "Esas son sıra numarası")
    ki = _number(args.get("karar_ilk_sira_no"), "Karar sıra numarası")
    ks = _number(args.get("karar_son_sira_no"), "Karar son sıra numarası")
    if ei is not None and es is not None and ei != es:
        raise ValueError("Bedesten uç noktasında esas sıra aralığı doğrulanamadı; tek sıra numarası filtrelenebilir.")
    if ki is not None and ks is not None and ki != ks:
        raise ValueError("Bedesten uç noktasında karar sıra aralığı doğrulanamadı; tek sıra numarası filtrelenebilir.")
    if ei is not None:
        base["esasNoSira"] = ei
    if ki is not None:
        base["kararNoSira"] = ki

    start = _date_value(args.get("baslangic_tarihi", ""))
    end = _date_value(args.get("bitis_tarihi", ""), end=True)
    if start:
        base["kararTarihiStart"] = start
    if end:
        base["kararTarihiEnd"] = end
    return base


def _decision_row(item: dict[str, Any]) -> dict[str, Any]:
    document_id = str(item.get("documentId") or "")
    return {
        "id": f"yargitay:{document_id}",
        "daire": item.get("birimAdi") or item.get("birimAd") or item.get("daire"),
        "esas_no": item.get("esasNo"),
        "karar_no": item.get("kararNo"),
        "karar_tarihi": item.get("kararTarihiStr") or item.get("kararTarihi"),
        "kaynak": f"{PUBLIC_DECISION_URL}/{document_id}" if document_id else None,
        "kesinlesme_durumu": item.get("kesinlesmeDurumu"),
    }


async def _search(args: dict[str, Any]) -> dict[str, Any]:
    base = _base_query(args)
    _, target = _unit_filter(str(args.get("daire") or ""))
    page_size = min(50, max(1, int(args.get("sayfa_boyutu") or args.get("sonuc_sayisi") or 10)))
    page = max(1, int(args.get("sayfa") or 1))

    result = await _post(
        "/searchDocuments",
        {**base, "pageSize": page_size, "pageNumber": page},
        paging=True,
    )
    items = result.get("emsalKararList")
    if not isinstance(items, list):
        raise RuntimeError("Bedesten arama yanıtında emsalKararList alanı bulunamadı.")

    response: dict[str, Any] = {
        "kaynak_sistemi": "Adalet Bakanlığı UYAP Mevzuat ve İçtihat / Bedesten",
        "karar_turu": str(args.get("karar_turu") or "Yargıtay Kararı"),
        "siralama": str(args.get("siralama") or "alaka"),
        "toplam_sonuc": int(result.get("total") or 0),
        "sayfa": page,
        "kararlar": [_decision_row(x) for x in items],
    }
    if target:
        response["filtreleme"] = {
            "daire": target,
            "sunucu_tarafinda": True,
            "bedesten_parametresi": "birimAdi",
        }
    return response


def _html_to_text(raw_html: str) -> str:
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return soup.get_text(separator="\n", strip=True)


async def _get_document(decision_id: str) -> str:
    raw_id = re.sub(r"^yargitay:", "", str(decision_id).strip(), flags=re.IGNORECASE)
    if not re.fullmatch(r"\d{1,30}", raw_id):
        raise ValueError("Karar kimliği sayısal olmalıdır; arama sonucundaki id değerini kullanın.")
    if raw_id in _doc_cache:
        return _doc_cache[raw_id]
    result = await _post(
        "/getDocumentContent", {"documentId": raw_id}, timeout=15.0
    )
    encoded = result.get("content")
    if not encoded:
        raise RuntimeError("Bedesten kararın tam metnini döndürmedi.")
    try:
        html = base64.b64decode(encoded, validate=True).decode("utf-8", errors="replace")
    except Exception as exc:
        raise RuntimeError("Bedesten karar içeriği Base64/UTF-8 olarak çözümlenemedi.") from exc
    mime = str(result.get("mimeType") or "text/html").lower()
    if "html" not in mime:
        raise RuntimeError(f"Beklenmeyen karar içeriği türü: {mime}")
    text = _html_to_text(html)
    if len(text) < 100:
        raise RuntimeError("Karar metni boş veya eksik döndü.")
    if len(_doc_cache) >= _CACHE_MAX:
        _doc_cache.pop(next(iter(_doc_cache)))
    _doc_cache[raw_id] = text
    return text


@mcp.tool
async def yargitay_daire_listesi() -> dict[str, Any]:
    """UYAP Bedesten'de arama yapılabilen Yargıtay genel kurulları ve daireleri."""
    return {"daireler": DAIRELER, "kaynak": "UYAP Bedesten"}


@mcp.tool
async def yargitay_karar_ara(
    aranan_kelime: str,
    karar_turu: str = "Yargıtay Kararı",
    siralama: str = "alaka",
    daire: str = "",
    esas_yil: str = "",
    esas_ilk_sira_no: str = "",
    esas_son_sira_no: str = "",
    karar_yil: str = "",
    karar_ilk_sira_no: str = "",
    karar_son_sira_no: str = "",
    baslangic_tarihi: str = "",
    bitis_tarihi: str = "",
    sayfa: int = 1,
    sayfa_boyutu: int = 10,
) -> dict[str, Any]:
    """UYAP Bedesten'de seçilen karar türünde arar; künyeyi ve resmî bağlantıyı döndürür.

    karar_turu: Yargıtay Kararı (varsayılan), Danıştay Kararı,
    Yerel Hukuk Mahkemesi Kararı, İstinaf Hukuk Mahkemesi Kararı veya
    Kanun Yararına Bozma Kararları. siralama 'alaka' (varsayılan) veya
    'tarih_yeniden_eskiye' olabilir. Tarihler YYYY-AA-GG biçimindedir.
    Yalnız Yargıtay aramalarında HGK, CGK veya ör. 3. Hukuk Dairesi için
    daire parametresini kullanın. Tam metin için sonuçtaki id değerini
    yargitay_karar_metni aracına aktarın.
    """
    args = locals()
    return await _search(args)


@mcp.tool
async def yargitay_karar_metni(karar_id: str) -> dict[str, Any]:
    """UYAP Bedesten'den arama sonucundaki karar kimliğiyle tam karar metnini getirir."""
    text = await _get_document(karar_id)
    raw_id = re.sub(r"^yargitay:", "", karar_id.strip(), flags=re.IGNORECASE)
    return {
        "id": f"yargitay:{raw_id}",
        "kaynak": f"{PUBLIC_DECISION_URL}/{raw_id}",
        "uzunluk": len(text),
        "metin": text,
    }


@mcp.tool
async def yargitay_toplu_arastirma(
    aranan_kelime: str,
    karar_turu: str = "Yargıtay Kararı",
    siralama: str = "alaka",
    daire: str = "",
    sonuc_sayisi: int = 20,
    metin_sayisi: int = 1,
    metin_bicimi: str = "pencere",
) -> dict[str, Any]:
    """Bedesten'de arama yapar ve en fazla iki kararın tam metnini aynı çağrıda getirir.

    siralama 'alaka' (varsayılan) veya 'tarih_yeniden_eskiye' seçilebilir.
    metin_bicimi='tam' tam metin; 'pencere' ilk 1800 karakteri döndürür.
    Kaynak hız sınırları nedeniyle metin_sayisi en fazla 2 olabilir.
    """
    if metin_bicimi not in ("tam", "pencere"):
        raise ValueError("metin_bicimi 'tam' veya 'pencere' olmalıdır.")
    count = min(2, max(0, int(metin_sayisi)))
    results = await _search({
        "aranan_kelime": aranan_kelime,
        "karar_turu": karar_turu,
        "siralama": siralama,
        "daire": daire,
        "sayfa_boyutu": min(50, max(1, int(sonuc_sayisi))),
        "sayfa": 1,
    })
    texts: list[dict[str, Any]] = []
    errors: list[str] = []
    for decision in results["kararlar"][:count]:
        try:
            full_text = await _get_document(decision["id"])
            texts.append({
                **decision,
                "metin": full_text if metin_bicimi == "tam" else full_text[:1800],
                "metin_tam_mi": True,
                "tam_metin_karakter_sayisi": len(full_text),
            })
        except Exception as exc:
            errors.append(f"{decision['id']}: {type(exc).__name__}: {exc}")
    results["metinler"] = texts
    results["metin_bicimi"] = metin_bicimi
    if errors:
        results["hatalar"] = errors
    return results



# ---------------------------------------------------------------------------
# Çok ifadeli arama, yakınlık taraması, BM25 sıralaması ve bağlam kurma.
# Bedesten'in kendi arama ve tam metin uç noktaları kullanılır. Anlamsal
# (vektör) arama yok: ücretsiz ortamda tüm külliyatı indekslemek mümkün değil.
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
MAX_PHRASES = 4
MAX_TEXT_DOCS = 10
DEFAULT_TYPES = ["Yargıtay Kararı"]
ALL_TYPES = list(KARAR_TURLERI)  # Yargıtay, Danıştay, yerel, istinaf, KYB


def _norm(value: str) -> str:
    """Türkçe büyük/küçük harf farkını gider (İ→i, I→ı)."""
    return str(value).replace("İ", "i").replace("I", "ı").lower()


def _canonical_id(decision_id: str) -> str:
    return re.sub(r"^yargitay:", "", str(decision_id).strip(), flags=re.IGNORECASE)


def _tokens(text: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), _norm(m.group())) for m in _TOKEN_RE.finditer(text)]


def _proximity_windows(text: str, terms: list[str], window: int = 15,
                       max_hits: int = 4, snippet: int = 300) -> list[str]:
    """Tüm terimlerin birbirine en çok `window` kelime uzaklıkta geçtiği pasajlar.

    Eşleşme kelime içinde alt dizge olarak yapılır; Türkçe ekler yakalanır.
    """
    terms_n = [_norm(t).strip() for t in terms if str(t).strip()]
    if not terms_n:
        return []
    tokens = _tokens(text)
    hits: list[str] = []
    last_end = -1
    for i, (start, end, word) in enumerate(tokens):
        if terms_n[0] not in word or start < last_end:
            continue
        span = tokens[max(0, i - window): i + window + 1]
        if all(any(t in item[2] for item in span) for t in terms_n[1:]):
            a = max(0, start - snippet // 2)
            b = min(len(text), end + snippet // 2)
            hits.append(" ".join(text[a:b].split()))
            last_end = b
            if len(hits) >= max_hits:
                break
    return hits


def _stems(text: str) -> list[str]:
    # Kaba Türkçe kök: ilk 5 harf; ekli biçimleri birleştirir.
    return [w[:5] for _, _, w in _tokens(text) if len(w) >= 3]


def _bm25_scores(docs: dict[str, str], query: str) -> dict[str, float]:
    """Yerel BM25 sıralaması (sözcüksel, harici model gerektirmez)."""
    import math
    q_terms = set(_stems(query))
    if not q_terms or not docs:
        return {k: 0.0 for k in docs}
    doc_stems = {k: _stems(v) for k, v in docs.items()}
    n = len(doc_stems)
    avgdl = sum(len(s) for s in doc_stems.values()) / max(1, n)
    df = {t: sum(1 for s in doc_stems.values() if t in s) for t in q_terms}
    k1, b = 1.5, 0.75
    scores: dict[str, float] = {}
    for key, stems in doc_stems.items():
        dl = len(stems) or 1
        score = 0.0
        for t in q_terms:
            tf = stems.count(t)
            if tf == 0:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * dl / avgdl))
        scores[key] = round(score, 4)
    return scores


async def _multi_search(phrases: list[str], base_args: dict[str, Any],
                        turler: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """İfade × karar türü için arama yapar, kararları künyeye göre tekilleştirir."""
    cleaned = [p for p in (str(x).strip() for x in phrases) if p][:MAX_PHRASES]
    if not cleaned:
        raise ValueError("En az bir arama ifadesi gerekli.")
    per_phrase: list[dict[str, Any]] = []
    merged: dict[str, dict[str, Any]] = {}
    for tur in turler:
        for phrase in cleaned:
            args = {**base_args, "aranan_kelime": phrase, "karar_turu": tur}
            if tur != "Yargıtay Kararı":
                args["daire"] = ""  # daire filtresi yalnız Yargıtay'da geçerli
            res = await _search(args)
            per_phrase.append({"karar_turu": tur, "ifade": phrase,
                               "toplam_sonuc": res["toplam_sonuc"], "bu_sayfada": len(res["kararlar"])})
            for row in res["kararlar"]:
                if row["id"] in merged:
                    merged[row["id"]]["bulundugu_ifadeler"].append(phrase)
                else:
                    merged[row["id"]] = {**row, "karar_turu": tur, "bulundugu_ifadeler": [phrase]}
    return per_phrase, list(merged.values())


def _resolve_types(karar_turleri: list[str] | None) -> list[str]:
    if not karar_turleri:
        return list(DEFAULT_TYPES)
    unknown = [t for t in karar_turleri if t not in KARAR_TURLERI]
    if unknown:
        raise ValueError("Tanınmayan karar_turleri: " + ", ".join(unknown)
                         + ". Geçerli değerler: " + ", ".join(KARAR_TURLERI))
    return list(dict.fromkeys(karar_turleri))


async def _text_or_error(decision_id: str) -> tuple[str | None, str | None]:
    try:
        return await _get_document(decision_id), None
    except Exception as exc:  # hata kaydı döner; metin uydurulmaz
        return None, f"{type(exc).__name__}: {exc}"


@mcp.tool
async def yargitay_coklu_arama(
    ifadeler: list[str],
    karar_turleri: list[str] | None = None,
    daire: str = "",
    baslangic_tarihi: str = "",
    bitis_tarihi: str = "",
    siralama: str = "alaka",
    sayfa_boyutu: int = 10,
) -> dict[str, Any]:
    """En çok 4 ifade ile, seçilen karar türlerinde (Yargıtay, Danıştay, yerel
    hukuk, istinaf/BAM, KYB) Bedesten'de arar. Kararlar künyeye göre tekilleştirilir.

    karar_turleri boşsa yalnız Yargıtay aranır. Tüm türler için
    karar_turleri=ALL_TYPES değerini gönderin (liste: Yargıtay Kararı,
    Danıştay Kararı, Yerel Hukuk Mahkemesi Kararı, İstinaf Hukuk Mahkemesi
    Kararı, Kanun Yararına Bozma Kararları). Liste yalnızca künyedir.
    """
    turler = _resolve_types(karar_turleri)
    base = {
        "daire": daire, "baslangic_tarihi": baslangic_tarihi, "bitis_tarihi": bitis_tarihi,
        "siralama": siralama, "sayfa_boyutu": min(50, max(1, int(sayfa_boyutu))), "sayfa": 1,
    }
    per_phrase, rows = await _multi_search(ifadeler, base, turler)
    return {
        "kaynak_sistemi": "Adalet Bakanlığı UYAP Mevzuat ve İçtihat / Bedesten",
        "ifadeler": per_phrase,
        "tekil_karar_sayisi": len(rows),
        "kararlar": rows,
        "uyari": "Liste yalnızca künyedir; tam metin okunmadan karar değerlendirilmez.",
    }


@mcp.tool
async def yargitay_metin_tara(
    karar_ids: list[str],
    terimler: list[str],
    yakinlik: int = 15,
    en_fazla_karar: int = 5,
) -> dict[str, Any]:
    """Verilen kararların TAM metninde terimleri yakınlık penceresiyle tarar.

    Tüm terimler birbirine en çok `yakinlik` kelime uzaklıkta geçen pasajlar
    döner. Metni okunamayan kararlar 'tam_metin_okundu: false' ile işaretlenir
    ve doğrulanmamış sayılır.
    """
    terms = [t for t in (str(x).strip() for x in terimler) if t]
    if not terms:
        raise ValueError("En az bir terim gerekli.")
    window = min(50, max(3, int(yakinlik)))
    limit = min(MAX_TEXT_DOCS, max(1, int(en_fazla_karar)))
    results = []
    for raw in karar_ids[:limit]:
        decision_id = _canonical_id(raw)
        text, error = await _text_or_error(decision_id)
        if text is None:
            results.append({"id": f"yargitay:{decision_id}", "tam_metin_okundu": False, "hata": error})
            continue
        pencereler = _proximity_windows(text, terms, window=window)
        results.append({
            "id": f"yargitay:{decision_id}",
            "kaynak": f"{PUBLIC_DECISION_URL}/{decision_id}",
            "tam_metin_okundu": True,
            "eslesme_sayisi": len(pencereler),
            "pencereler": pencereler,
        })
    return {"terimler": terms, "yakinlik_kelime": window, "sonuclar": results}


@mcp.tool
async def yargitay_baglam_kur(
    durum: str,
    ifadeler: list[str],
    karar_turleri: list[str] | None = None,
    anahtar_terimler: list[str] | None = None,
    daire: str = "",
    baslangic_tarihi: str = "",
    bitis_tarihi: str = "",
    en_fazla_karar: int = 5,
    yakinlik: int = 20,
) -> dict[str, Any]:
    """Bir hukuki durum için bağlam kurar: çok ifadeli ve çok türlü arama,
    ilk adayların tam metnini okuma, yerel BM25 ile durum metnine göre sıralama
    ve anahtar terim pasajları.

    Yorum yapmaz; baskın görüşü bu araç belirlemez. Metni okunamayan kararlar
    'doğrulanmamış' sayılır, pasaj içermez ve listenin sonuna konur.
    """
    if not str(durum).strip():
        raise ValueError("Hukuki durum metni boş olamaz.")
    turler = _resolve_types(karar_turleri)
    base = {
        "daire": daire, "baslangic_tarihi": baslangic_tarihi, "bitis_tarihi": bitis_tarihi,
        "siralama": "alaka", "sayfa_boyutu": 10, "sayfa": 1,
    }
    per_phrase, rows = await _multi_search(ifadeler, base, turler)
    limit = min(MAX_TEXT_DOCS, max(1, int(en_fazla_karar)))
    terms = [t for t in (str(x).strip() for x in (anahtar_terimler or [])) if t]
    window = min(50, max(3, int(yakinlik)))

    texts: dict[str, str] = {}
    errors: dict[str, str] = {}
    for row in rows[:limit]:
        decision_id = _canonical_id(row["id"])
        text, error = await _text_or_error(decision_id)
        if text is None:
            errors[row["id"]] = error or "bilinmeyen hata"
        else:
            texts[row["id"]] = text

    scores = _bm25_scores(texts, f"{durum} {' '.join(ifadeler)}")
    ordered = sorted(texts, key=lambda k: scores.get(k, 0.0), reverse=True)
    karar_listesi: list[dict[str, Any]] = []
    for key in ordered:
        row = next(r for r in rows if r["id"] == key)
        entry = {**row, "tam_metin_okundu": True, "durum_skoru": scores.get(key, 0.0)}
        text = texts[key]
        if terms:
            entry["pencereler"] = _proximity_windows(text, terms, window=window)
        else:
            entry["metin_baslangici"] = " ".join(text[:600].split())
        karar_listesi.append(entry)
    for key, error in errors.items():
        row = next(r for r in rows if r["id"] == key)
        karar_listesi.append({**row, "tam_metin_okundu": False, "durum": "doğrulanmamış", "hata": error})

    return {
        "durum": durum.strip(),
        "kaynak_sistemi": "Adalet Bakanlığı UYAP Mevzuat ve İçtihat / Bedesten",
        "ifadeler": per_phrase,
        "karar_turleri": turler,
        "tekil_karar_sayisi": len(rows),
        "incelenen_karar_sayisi": len(texts) + len(errors),
        "dogrulanmamis_karar_sayisi": len(errors),
        "siralama_yontemi": "yerel BM25 (sözcüksel, anlamsal değil)",
        "anahtar_terimler": terms,
        "kararlar": karar_listesi,
        "uyari": "Bu çıktı kararları ve pasajları verir; baskın görüş ve sonuç hukukçu tarafından değerlendirilmelidir.",
    }


# ---------------------------------------------------------------------------
# Doğrulama araçları: künye, alıntı ve atıf denetimi (yalnızca Bedesten).
# ---------------------------------------------------------------------------

_NO_RE = re.compile(r"(\d{4})\s*/\s*(\d{1,6})")
_CITATION_RE = re.compile(
    r"(\d{4})\s*/\s*(\d{1,6})\s*E\.?(?:\s*,?\s*)(?:(\d{4})\s*/\s*(\d{1,6})\s*K\.?)?"
)
MAX_CITATIONS = 10


def _split_no(value: str) -> tuple[int, int]:
    m = _NO_RE.fullmatch(str(value).strip())
    if not m:
        raise ValueError("Numara 'YYYY/SıraNo' biçiminde olmalıdır, ör. 2025/2668.")
    return int(m.group(1)), int(m.group(2))


async def _find_by_numbers(esas: str, karar: str, karar_turu: str = "Yargıtay Kararı") -> list[dict[str, Any]]:
    esas_yil, esas_sira = _split_no(esas)
    karar_yil, karar_sira = _split_no(karar)
    # Bedesten bir ifade ister; numara filtreleri sonucu zaten daraltır.
    res = await _search({
        "aranan_kelime": "karar", "karar_turu": karar_turu,
        "esas_yil": str(esas_yil), "esas_ilk_sira_no": str(esas_sira), "esas_son_sira_no": str(esas_sira),
        "karar_yil": str(karar_yil), "karar_ilk_sira_no": str(karar_sira), "karar_son_sira_no": str(karar_sira),
        "sayfa_boyutu": 5, "sayfa": 1,
    })
    return res["kararlar"]


@mcp.tool
async def yargitay_kunye_dogrula(
    esas_no: str,
    karar_no: str,
    karar_turu: str = "Yargıtay Kararı",
) -> dict[str, Any]:
    """Esas ve karar numarasıyla kararı Bedesten'de bulur; künyeyi döner.

    Örnek: esas_no='2025/2668', karar_no='2025/5244'. Bulunamazsa
    'bulundu: false' döner; bu, kararın olmadığı anlamına gelmez, yalnızca
    bu kaynakta bulunamadığını gösterir.
    """
    rows = await _find_by_numbers(esas_no, karar_no, karar_turu)
    return {
        "esas_no": esas_no.strip(), "karar_no": karar_no.strip(),
        "karar_turu": karar_turu, "bulundu": bool(rows),
        "eslesen_kararlar": rows[:5],
        "kaynak_sistemi": "Adalet Bakanlığı UYAP Mevzuat ve İçtihat / Bedesten",
    }


def _norm_space(value: str) -> str:
    return " ".join(_norm(value).split())


@mcp.tool
async def yargitay_alinti_dogrula(karar_id: str, alinti: str) -> dict[str, Any]:
    """Verilen alıntının karar tam metninde birebir (boşluk ve büyük/küçük harf
    farkı hariç) geçip geçmediğini kontrol eder.

    Eşleşme yoksa 'eslesti: false' döner; alıntı kararda yoksa yanlış ya da
    uydurma olabilir. Yakın eşleşme aranmaz.
    """
    quote = _norm_space(alinti)
    if len(quote) < 15:
        raise ValueError("Doğrulama için en az 15 karakterlik alıntı gerekir.")
    decision_id = _canonical_id(karar_id)
    text, error = await _text_or_error(decision_id)
    if text is None:
        return {"id": f"yargitay:{decision_id}", "tam_metin_okundu": False, "eslesti": None,
                "durum": "doğrulanmamış", "hata": error}
    found = quote in _norm_space(text)
    return {
        "id": f"yargitay:{decision_id}",
        "kaynak": f"{PUBLIC_DECISION_URL}/{decision_id}",
        "tam_metin_okundu": True,
        "eslesti": found,
        "durum": "doğrulandı" if found else "eşleşmedi",
    }


def _parse_citations(text: str) -> list[tuple[str, str]]:
    """Metinde 'YYYY/N E.' ve 'YYYY/N K.' biçimli esas-karar çiftlerini ayıklar."""
    pairs: list[tuple[str, str]] = []
    for m in _CITATION_RE.finditer(text):
        esas = f"{m.group(1)}/{m.group(2)}"
        if m.group(3) and m.group(4):
            pairs.append((esas, f"{m.group(3)}/{m.group(4)}"))
    return pairs


@mcp.tool
async def yargitay_atif_denetle(metin: str) -> dict[str, Any]:
    """Bir metindeki 'YYYY/N E., YYYY/M K.' biçimli Yargıtay atıflarını ayıklar ve
    her birini Bedesten'de künyesiyle doğrular.

    En fazla 10 atıf denetlenir. 'bulundu: false' olan atıflar kaynakta
    bulunamadı demektir; yanlış ya da uydurma olabilir, ama bu kesin bir hüküm
    değildir. Metni okunamayan atıflar 'doğrulanmamış' işaretlenir.
    """
    pairs = _parse_citations(metin or "")
    if not pairs:
        return {"atif_sayisi": 0, "sonuclar": [],
                "uyari": "Metinde 'YYYY/N E., YYYY/M K.' biçiminde atıf bulunamadı."}
    results = []
    for esas, karar in pairs[:MAX_CITATIONS]:
        try:
            rows = await _find_by_numbers(esas, karar)
            results.append({"esas_no": esas, "karar_no": karar, "bulundu": bool(rows),
                            "durum": "doğrulandı" if rows else "bulunamadı",
                            "eslesen_kararlar": rows[:3]})
        except Exception as exc:
            results.append({"esas_no": esas, "karar_no": karar, "bulundu": None,
                            "durum": "doğrulanmamış", "hata": f"{type(exc).__name__}: {exc}"})
    return {
        "atif_sayisi": len(pairs),
        "denetlenen": min(len(pairs), MAX_CITATIONS),
        "sonuclar": results,
        "uyari": "'bulunamadı' kesin hüküm değildir; kaynak kapsamı sınırlı olabilir.",
    }


@mcp.tool
async def dilekce_udf_olustur(
    antet: list[str],
    mahkeme: str,
    dosya_no: str,
    taraflar: list[str],
    konu: str,
    aciklamalar: list[str],
    deliller: list[str],
    sonuc_istem: list[str],
    tarih: str,
    imza_adi: str,
    kararlar: list[dict[str, Any]] | None = None,
    ekler: list[str] | None = None,
    hukuki_dayanak: str = "",
) -> dict[str, Any]:
    """Dilekçeyi düz metin ve UYAP UDF (base64 ZIP) olarak üretir.

    kararlar: [{gerekce_no, daire, tarih, esas, karar, alinti, dogrulandi}].
    dogrulandi=true olmayan karar reddedilir. Antet ve kişisel bilgiler
    parametre olarak verilir; sunucu kodunda saklanmaz.
    """
    return build_petition({
        "antet": antet, "mahkeme": mahkeme, "dosya_no": dosya_no, "taraflar": taraflar,
        "konu": konu, "aciklamalar": aciklamalar, "deliller": deliller,
        "sonuc_istem": sonuc_istem, "tarih": tarih, "imza_adi": imza_adi,
        "kararlar": kararlar or [], "ekler": ekler or [], "hukuki_dayanak": hukuki_dayanak,
    })


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
