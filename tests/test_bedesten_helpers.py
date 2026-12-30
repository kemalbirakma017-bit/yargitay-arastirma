import unittest

import bedesten_server as server


class BedestenHelpersTest(unittest.TestCase):
    def test_unit_filter_accepts_general_assemblies(self):
        self.assertEqual(server._unit_filter("Hukuk Genel Kurulu"), ("HGK", "Hukuk Genel Kurulu"))
        self.assertEqual(server._unit_filter("Ceza Genel Kurulu"), ("CGK", "Ceza Genel Kurulu"))

    def test_unit_filter_accepts_chamber_name(self):
        self.assertEqual(server._unit_filter("3. Hukuk Dairesi"), ("H3", "3. Hukuk Dairesi"))

    def test_unit_filter_rejects_unknown_chamber(self):
        with self.assertRaises(ValueError):
            server._unit_filter("99. Hukuk Dairesi")

    def test_date_filter_accepts_valid_date(self):
        self.assertEqual(server._date_value("2026-11-23"), "2026-11-23T00:00:00.000Z")
        self.assertEqual(server._date_value("2026-11-23", end=True), "2026-11-23T23:59:59.999Z")

    def test_date_filter_rejects_impossible_calendar_date(self):
        with self.assertRaises(ValueError):
            server._date_value("2026-02-30")

    def test_search_query_rejects_empty_phrase(self):
        with self.assertRaises(ValueError):
            server._base_query({"aranan_kelime": "   "})

    def test_search_query_sends_unit_filter_to_bedesten(self):
        query = server._base_query({
            "aranan_kelime": "uyuşturucu",
            "daire": "Ceza Genel Kurulu",
        })
        self.assertEqual(query["birimAdi"], "Ceza Genel Kurulu")

    def test_search_query_keeps_exact_year_and_number_filters(self):
        query = server._base_query({
            "aranan_kelime": "sulh ile elde edilen menfaat",
            "esas_yil": "2025",
            "esas_ilk_sira_no": "2668",
            "karar_yil": "2025",
        })
        self.assertEqual(query["phrase"], "sulh ile elde edilen menfaat")
        self.assertEqual(query["esasNoYil"], 2025)
        self.assertEqual(query["esasNoSira"], 2668)
        self.assertEqual(query["kararNoYil"], 2025)

    def test_decision_row_uses_source_identifier_and_official_url(self):
        row = server._decision_row({
            "documentId": "123456",
            "birimAdi": "Yargıtay 3. Hukuk Dairesi",
            "esasNo": "2025/2668",
            "kararNo": "2025/5244",
            "kararTarihiStr": "2025-12-01",
        })
        self.assertEqual(row["id"], "yargitay:123456")
        self.assertEqual(row["kaynak"], "https://mevzuat.adalet.gov.tr/ictihat/123456")
        self.assertEqual(row["esas_no"], "2025/2668")


if __name__ == "__main__":
    unittest.main()


class ContextHelpersTest(unittest.TestCase):
    def test_norm_handles_turkish_case(self):
        self.assertEqual(server._norm("İSTANBUL Irmak"), "istanbul ırmak")

    def test_canonical_id_strips_prefix(self):
        self.assertEqual(server._canonical_id("yargitay:123"), "123")
        self.assertEqual(server._canonical_id("123"), "123")

    def test_proximity_matches_turkish_suffixes_within_window(self):
        text = "Kiranın artırılması talebi, kiracının ödeme güçlüğü nedeniyle reddedildi."
        hits = server._proximity_windows(text, ["kira", "ödeme"], window=10)
        self.assertEqual(len(hits), 1)

    def test_proximity_rejects_terms_far_apart(self):
        filler = " ".join(["söz"] * 60)
        text = f"kira {filler} ödeme"
        self.assertEqual(server._proximity_windows(text, ["kira", "ödeme"], window=5), [])

    def test_proximity_empty_terms_returns_nothing(self):
        self.assertEqual(server._proximity_windows("metin", []), [])


class Bm25AndTypesTest(unittest.TestCase):
    def test_bm25_ranks_document_with_query_terms_higher(self):
        docs = {
            "a": "kiracının tahliye talebi kira bedeli artırımı",
            "b": "satım sözleşmesi ayıp ihbar süresi",
        }
        scores = server._bm25_scores(docs, "kira bedeli tahliye")
        self.assertGreater(scores["a"], scores["b"])

    def test_bm25_empty_inputs(self):
        self.assertEqual(server._bm25_scores({}, "kira"), {})
        self.assertEqual(server._bm25_scores({"a": "kira"}, ""), {"a": 0.0})

    def test_resolve_types_defaults_to_yargitay(self):
        self.assertEqual(server._resolve_types(None), ["Yargıtay Kararı"])

    def test_resolve_types_accepts_all_courts(self):
        types = server._resolve_types(server.ALL_TYPES)
        self.assertIn("Yerel Hukuk Mahkemesi Kararı", types)
        self.assertIn("İstinaf Hukuk Mahkemesi Kararı", types)

    def test_resolve_types_rejects_unknown(self):
        with self.assertRaises(ValueError):
            server._resolve_types(["Anayasa Mahkemesi Kararı"])


class VerificationHelpersTest(unittest.TestCase):
    def test_split_no_parses_esas_and_karar(self):
        self.assertEqual(server._split_no("2025/2668"), (2025, 2668))

    def test_split_no_rejects_bad_format(self):
        with self.assertRaises(ValueError):
            server._split_no("2025-2668")

    def test_parse_citations_pairs_esas_and_karar(self):
        text = "Yargıtay 3. HD, 2019/1234 E., 2020/5678 K. sayılı kararında ..."
        self.assertEqual(server._parse_citations(text), [("2019/1234", "2020/5678")])

    def test_parse_citations_ignores_unpaired(self):
        self.assertEqual(server._parse_citations("2019/1234 E. tek başına"), [])

    def test_norm_space_ignores_case_and_whitespace(self):
        self.assertEqual(server._norm_space("Kira   Bedeli\n Artışı"), "kira bedeli artışı")
