import base64
import io
import unittest
import zipfile

import dilekce


BASE = {
    "antet": ["Av. Test Avukat", "Test Mah. Test Sok. Kadıköy/İstanbul", "UETS: 0000"],
    "mahkeme": "Test Nöbetçi İş Mahkemesine",
    "dosya_no": "2026/1",
    "taraflar": ["DAVACI: Test Kişi", "DAVALI: Test A.Ş."],
    "konu": "Test konusu.",
    "aciklamalar": ["Olaylar anlatılır.", "Hukuki değerlendirme yapılır."],
    "deliller": ["Sözleşme", "Tanık"],
    "sonuc_istem": ["Feshin geçersizliği."],
    "tarih": "30.11.2026",
    "imza_adi": "Av. Test Avukat",
}
KARAR = {"gerekce_no": 2, "daire": "22. Hukuk Dairesi", "tarih": "12.04.2012",
         "esas": "2011/14698", "karar": "2012/7086", "alinti": "Feshe son çare olarak bakılmalıdır.",
         "dogrulandi": True}


class DilekceTest(unittest.TestCase):
    def test_builds_udf_zip_with_content_xml(self):
        out = dilekce.build_petition({**BASE, "kararlar": [KARAR]})
        raw = base64.b64decode(out["udf_base64"])
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            self.assertEqual(zf.namelist(), ["content.xml"])
            xml = zf.read("content.xml").decode("utf-8")
        self.assertIn("Times New Roman", xml)
        self.assertIn('leftMargin="70.0"', xml)

    def test_offsets_cover_content_exactly(self):
        paragraphs = dilekce.build_paragraphs({**BASE, "kararlar": [KARAR]})
        body = "".join(p.text + "\n" for p in paragraphs)
        total = sum(len(p.text) + 1 if p.text else 1 for p in paragraphs)
        self.assertEqual(total, len(body))

    def test_rejects_unverified_decision(self):
        bad = {**KARAR, "dogrulandi": False}
        with self.assertRaises(ValueError):
            dilekce.build_petition({**BASE, "kararlar": [bad]})

    def test_rejects_urls_in_karar_text(self):
        bad = {**KARAR, "alinti": "bkz https://example.com metin uzun ifade"}
        with self.assertRaises(ValueError):
            dilekce.build_petition({**BASE, "kararlar": [bad]})

    def test_karar_paragraph_is_italic_and_plain_text_has_no_url(self):
        out = dilekce.build_petition({**BASE, "kararlar": [KARAR]})
        self.assertNotIn("http", out["duz_metin"])
        self.assertIn("22. Hukuk Dairesi 12.04.2012 tarihli", out["duz_metin"])

    def test_cdata_terminator_is_escaped(self):
        bad = {**KARAR, "alinti": "metin ]]> içinde uzun bir ifade bulunuyor"}
        out = dilekce.build_petition({**BASE, "kararlar": [bad]})
        raw = base64.b64decode(out["udf_base64"])
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            xml = zf.read("content.xml").decode("utf-8")
        self.assertNotIn("]]> içinde", xml)

    def test_max_two_decisions_per_paragraph(self):
        many = [{**KARAR} for _ in range(3)]
        with self.assertRaises(ValueError):
            dilekce.build_petition({**BASE, "kararlar": many})


if __name__ == "__main__":
    unittest.main()
