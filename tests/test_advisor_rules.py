"""Regressions from the September 2026 advisor review."""

import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


try:
    import openai  # noqa: F401
except ImportError:
    sys.modules["openai"] = types.SimpleNamespace(OpenAI=object)

from api.scenario_planner import _find_matching_skus_for_flow_a
from api.chat import run_chat_turn, _is_catalog_browse_request
from api.product_rules import camera_family_key, camera_family_variants, hard_mismatch, is_selected_source_distribution, mentioned_catalog_skus, requested_distance_m, requested_ports, requested_video
from api import db


class AdvisorRulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.DB_PATH = Path(__file__).resolve().parents[1] / "products.db"

    def test_exact_and_unique_short_model_names(self):
        conn = db.get_conn()
        try:
            for query in ("BG-IPGEAR-XTREME-F", "xtreme-f", "IPGEAR XTREME F"):
                with self.subTest(query=query):
                    self.assertEqual(mentioned_catalog_skus(conn, query), ["BG-IPGEAR-XTREME-F"])
            self.assertEqual(mentioned_catalog_skus(conn, "BG-IPGEAR-XTREME-CORE"),
                             ["BG-IPGEAR-XTREME-CORE"])
            self.assertEqual(mentioned_catalog_skus(conn, "compare BG-IPGEAR-XTREME and BG-IPGEAR-XTREME-F"),
                             ["BG-IPGEAR-XTREME", "BG-IPGEAR-XTREME-F"])
            self.assertEqual(mentioned_catalog_skus(conn, "xtreme-w"), [])
        finally:
            conn.close()

    @patch("api.chat.OpenAI")
    def test_short_model_lookup_skips_clarification_and_ranking(self, mock_openai):
        for query in ("xtreme-f", "BG-IPGEAR-XTREME-F", "show me xtreme-f"):
            with self.subTest(query=query):
                result = run_chat_turn([], query, {})
                self.assertTrue(result["ready_to_search"])
                self.assertEqual(result["_scenario_plan"]["flow"], "catalog_listing")
                self.assertEqual(result["search_query"], "BG-IPGEAR-XTREME-F")
                self.assertEqual(_find_matching_skus_for_flow_a([], {}, result["search_query"]),
                                 ["BG-IPGEAR-XTREME-F"])
        mock_openai.assert_not_called()

    def test_8k_four_sources_one_tv(self):
        skus = _find_matching_skus_for_flow_a(
            ["switcher"], {},
            "I have four HDMI sources, two at 8K/4K120, and 1 TV. Need a switcher.",
        )
        self.assertIn("BG-8K-HS41A", skus)
        self.assertIn("BG-8K-HS41AR", skus)
        self.assertIn("BG-8K-HS41", skus)  # Now present in the full site feed.
        self.assertIn("BG-8K-42MA", skus)
        self.assertNotIn("BG-UHD-MVS42MA", skus)
        self.assertNotIn("BG-PSC7X2", skus)
        self.assertNotIn("BG-8K-HS21A", skus)

    def test_explicit_8k_excludes_4k_partial_cards(self):
        skus = _find_matching_skus_for_flow_a(
            ["switcher"], {}, "Need a 4x1 switcher with 8K compatibility."
        )
        self.assertTrue(skus)
        self.assertTrue(all("8K" in sku for sku in skus))

    def test_selected_8k_source_to_all_displays_is_a_splitter(self):
        question = "I have two 8K HDMI sources and need to send one of them to eight displays. 15 feet."
        self.assertTrue(is_selected_source_distribution(question))
        self.assertEqual(requested_ports(question), (2, 8))
        for category in (["splitter"], ["matrix switcher"], ["switcher"]):
            with self.subTest(category=category):
                skus = _find_matching_skus_for_flow_a(category, {}, question)
                self.assertIn("BG-8K-28A", skus)
                self.assertNotIn("BG-UHD-DA2X8", skus)
        self.assertFalse(is_selected_source_distribution(
            "I need two sources on eight displays with independent routing."
        ))

    def test_verified_preorder_shipping_note_is_not_invented_or_repeated(self):
        from api.universal_engine import _verified_shipping_suffix

        product = {"id": "BG-8K-28A", "stock_status": "Pre-Order",
                   "shipping_estimate": "Shipping Q4 2026"}
        answer = "Best pick for your case: BG-8K-28A - Fits all eight displays."
        self.assertIn("Q4 2026", _verified_shipping_suffix(answer, [product]))
        self.assertEqual(_verified_shipping_suffix(answer + " Ships Q4 2026.", [product]), "")
        self.assertEqual(_verified_shipping_suffix(answer, [{**product, "shipping_estimate": None}]), "")

    def test_usb_peripheral_matrix_does_not_search_hdmi_matrices(self):
        examples = [
            (["usb matrix switcher"], "4x4 USB matrix switcher"),
            (["matrix switcher"], "4x4 USB matrix switcher"),
            (["usb switch"], "Four computers need to share the same USB devices, four devices total"),
        ]
        for categories, question in examples:
            with self.subTest(question=question, categories=categories):
                self.assertEqual(_find_matching_skus_for_flow_a(categories, {}, question), ["BG-USM-44"])

    def test_hdmi_kvm_long_and_short_phrasings_find_video_kvm(self):
        for categories, question in (
            (["HDMI KVM switch"], "I need an HDMI KVM switch so I can control 4 computers from one keyboard, mouse and monitor."),
            (["KVM switch"], "4-port KVM switch, HDMI, 4K, USB keyboard and mouse, one monitor."),
        ):
            with self.subTest(question=question):
                skus = _find_matching_skus_for_flow_a(categories, {}, question)
                self.assertIn("BG-UHD-KVM41A", skus)
                self.assertNotIn("BG-USM-44", skus)
                self.assertNotIn("BG-8K-KVM21A", skus)

    def test_usb_matrix_chat_to_product_card_pipeline(self):
        from api.chat import run_chat_turn
        from api.universal_engine import stream_flow_a_recommendation

        turn = run_chat_turn([], "4x4 USB matrix switcher", {})
        plan = turn["_scenario_plan"]
        skus = _find_matching_skus_for_flow_a(
            plan["requested_categories"], turn["_scenario_answers"], turn["search_query"]
        )
        self.assertEqual(skus, ["BG-USM-44"])
        stream = stream_flow_a_recommendation(
            question=turn["search_query"], candidate_skus=skus, session={},
            requested_categories=plan["requested_categories"],
            answers=turn["_scenario_answers"], plan=plan,
        )
        self.assertEqual(next(stream), ("product", "BG-USM-44", "perfect"))
        stream.close()

    def test_ndi_variant_of_streaming_encoder(self):
        skus = _find_matching_skus_for_flow_a(
            ["streaming encoder"], {}, "Need a 1080p60 streaming encoder with NDI output."
        )
        self.assertIn("BG-STREAM-NE", skus)
        self.assertNotIn("BG-STREAM-E", skus)

    def test_4k_ndi_excludes_1080p_encoder(self):
        skus = _find_matching_skus_for_flow_a(
            ["streaming encoder"], {}, "Need 4K HDMI to NDI streaming encoder."
        )
        self.assertNotIn("BG-STREAM-NE", skus)

    def test_nutrix_is_medical_only(self):
        general = _find_matching_skus_for_flow_a(
            ["ptz camera"], {}, "Need a PTZ camera for a conference room."
        )
        medical = _find_matching_skus_for_flow_a(
            ["ptz camera"], {}, "Need a PTZ camera for a medical clinic."
        )
        self.assertNotIn("BG-NUTRIX", general)
        self.assertIn("BG-NUTRIX", medical)
        stocked = {"id": "BG-NUTRIX", "name": "medical PTZ camera", "category": "camera",
                   "stock_status": "In Stock"}
        self.assertEqual(hard_mismatch(stocked, {}, "conference room"),
                         "medical-only camera outside a medical scenario")
        self.assertIsNone(hard_mismatch(stocked, {}, "medical clinic"))

    def test_out_of_stock_is_never_a_recommendation(self):
        self.assertEqual(
            hard_mismatch(
                {"id": "BG-DA-14", "name": "HDMI splitter", "stock_status": "Out of Stock"},
                None, "one HDMI input and four displays", ["splitter"],
            ),
            "product is not available for purchase",
        )

    def test_any_discontinued_marker_is_never_a_recommendation(self):
        for product in (
            {"id": "OLD-1", "stock_status": "Discontinued"},
            {"id": "OLD-2", "stock_status": "Limited Stock", "site_category": "Discontinued"},
            {"id": "OLD-3", "stock_status": "In Stock", "site_categories_raw": '["Cameras", "Discontinued Products"]'},
        ):
            self.assertEqual(hard_mismatch(product, None, "camera"), "product is discontinued")

    def test_sanity_filter_cannot_restore_hard_mismatch(self):
        from api.universal_engine import _sanity_filter_candidates

        perfect, partial = _sanity_filter_candidates(
            ["BG-UHD-42M", "BG-8K-HS41A"], ["switcher"], {}, {},
            "Need a 4x1 switcher with 8K compatibility.",
        )
        self.assertEqual(perfect + partial, ["BG-8K-HS41A"])

    def test_classifier_failure_does_not_restore_4k_products(self):
        from api import universal_engine

        with patch.object(universal_engine, "OpenAI", side_effect=RuntimeError("offline")):
            perfect, partial = universal_engine._sanity_filter_candidates(
                ["BG-UHD-42M", "BG-8K-HS41A", "BG-8K-HS41AR"],
                ["switcher"], {}, {}, "Need a 4x1 8K switcher.",
            )
        self.assertNotIn("BG-UHD-42M", perfect + partial)
        self.assertEqual(set(perfect + partial), {"BG-8K-HS41A", "BG-8K-HS41AR"})

    def test_camera_and_switcher_both_survive_multi_device_filter(self):
        from api import universal_engine

        question = "Four 4K HDMI PTZ cameras with 12x zoom and a four-input production switcher"
        candidates = ["BG-ADAMO-4K12X-B", "BG-QUADFUSION-4K", "BG-8K-HS41"]
        with patch.object(universal_engine, "OpenAI", side_effect=RuntimeError("offline")):
            perfect, partial = universal_engine._sanity_filter_candidates(
                candidates, ["PTZ cameras", "production switcher"], {}, {}, question,
            )
        self.assertIn("BG-ADAMO-4K12X-B", perfect + partial)
        self.assertIn("BG-QUADFUSION-4K", perfect + partial)

    def test_classifier_cannot_omit_requested_camera_category(self):
        from api import universal_engine

        response = types.SimpleNamespace(
            usage=None,
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=json.dumps({
                "perfect": ["BG-QUADFUSION-4K"], "partial": [],
                "removed": [{"sku": "BG-ADAMO-4K12X-B", "rule": 1}],
            })))],
        )
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test"}), patch.object(universal_engine, "OpenAI") as client:
            client.return_value.chat.completions.create.return_value = response
            perfect, partial = universal_engine._sanity_filter_candidates(
                ["BG-ADAMO-4K12X-B", "BG-QUADFUSION-4K"],
                ["PTZ cameras", "production switcher"], {}, {},
                "Four 4K HDMI PTZ cameras with 12x zoom and a four-input production switcher",
            )
        self.assertEqual(perfect, ["BG-QUADFUSION-4K"])
        self.assertEqual(partial, ["BG-ADAMO-4K12X-B"])
        client.return_value.chat.completions.create.assert_called_once()

    def test_multi_device_response_instructions_include_each_category(self):
        from api.universal_engine import _build_flow_a_system

        prompt = _build_flow_a_system(multi_category=True)
        self.assertIn("Never omit an entire requested category", prompt)
        self.assertNotIn("PARTIAL MATCHES\" section (when present alongside PERFECT MATCHES) → ignore", prompt)

    def test_camera_family_keeps_signal_type_and_lists_colors(self):
        conn = db.get_conn()
        variants = camera_family_variants(conn, "BG-ADAMO-4KND12X-B")
        conn.close()
        skus = {item["id"] for item in variants}
        self.assertIn("BG-ADAMO-4KND12X-W", skus)
        self.assertIn("BG-ADAMO-4KND25X-B", skus)
        self.assertNotIn("BG-ADAMO-4KDA12X-B", skus)

    def test_new_31x_camera_joins_existing_family(self):
        self.assertEqual(
            camera_family_key("BG-ADAMO-4KND31X-W-31"),
            camera_family_key("BG-ADAMO-4KND25X-B"),
        )

    def test_feed_aliases_are_not_duplicate_products(self):
        from sync_catalog_feed import _camera_alias, _base_interface, PROFILES

        self.assertTrue(_camera_alias("BG-ADAMO-4KND25X-W-31", {"BG-ADAMO-4KND25X-W"}))
        self.assertFalse(_camera_alias("BG-ADAMO-4KND31X-W-31", {"BG-ADAMO-4KND25X-W"}))
        capture = _base_interface("BG-8KCH", PROFILES["BG-8KCH"])
        self.assertEqual(capture["max_res"], "4K60")
        self.assertIn("USB capture output is limited to 4K60", capture["notes"])
        product = {"id": "BG-8KCH", "name": "8K input / 4K capture card", "category": "capture"}
        self.assertEqual(
            hard_mismatch(product, capture, "Need an 8K capture card", ["capture"]),
            "capture output resolution is below the requested format",
        )

    def test_vp_receiver_and_kit_have_distinct_signal_roles(self):
        from sync_catalog_feed import _base_interface, PROFILES

        receiver = _base_interface("BG-4K-VP-R", PROFILES["BG-4K-VP-R"])
        kit = _base_interface("BG-4K-VP1616PRO", PROFILES["BG-4K-VP1616PRO"])
        self.assertEqual(receiver["primary_fn"], "extender-rx")
        self.assertEqual(receiver["in_hdmi"], 0)
        self.assertEqual(kit["in_hdmi_count"], 16)
        self.assertEqual(kit["out_hdmi_count"], 16)

    def test_matrix_with_multiview_feature_is_still_a_matrix(self):
        product = {"id": "BG-4K-VP1616", "name": "16x16 matrix video wall multiviewer",
                   "category": "switcher", "stock_status": "In Stock"}
        interface = {"primary_fn": "matrix-switcher", "in_hdmi_count": 16,
                     "out_hdmi_count": 16, "supports_4k": 1, "max_res": "4K60"}
        self.assertIsNone(hard_mismatch(product, interface, "16x16 seamless video wall matrix", ["switcher"]))

    def test_specific_generator_category_survives_db_alias_expansion(self):
        skus = _find_matching_skus_for_flow_a(
            ["test pattern generator"], {}, "Test pattern generator for 8K displays"
        )
        self.assertIn("BG-AVTPG-MINI-G2", skus)

    def test_round3_sdi_fiber_and_splitter_use_sdi_hardware(self):
        fiber = _find_matching_skus_for_flow_a(["extender"], {}, "12G-SDI over fiber, about 3 miles")
        self.assertEqual(fiber, ["BG-FES12G"])
        splitter = _find_matching_skus_for_flow_a(["SDI distribution amplifier"], {},
                                                   "Split one 12G-SDI feed to 4 monitors")
        self.assertEqual(splitter[0], "BG-DA-12GS1X4")
        self.assertNotIn("BG-3GS14", splitter)

    def test_round3_dante_switch_and_usb_quad_view(self):
        dante = _find_matching_skus_for_flow_a(["presentation switcher"], {},
                                                "Dante presentation switcher with HDMI and USB-C, four sources, 4K")
        self.assertEqual(dante, ["BG-PSC51-4K"])
        quad = _find_matching_skus_for_flow_a(["quad-view processor"], {},
                                               "Quad-view processor with USB capture")
        self.assertIn("BG-UHD-QVP-4X2", quad)

    def test_eight_screen_wall_does_not_use_four_screen_processor(self):
        skus = _find_matching_skus_for_flow_a(["video wall processor"], {},
                                               "Video wall, 2 rows of 4 TVs, two sources, 30 feet, 4K")
        self.assertNotIn("BG-UHD-VW24", skus)
        self.assertTrue(skus)

    def test_taa_requirement_uses_officially_verified_list(self):
        good = {"id": "BG-4K-44MA", "name": "4x4 matrix", "category": "switcher",
                "stock_status": "In Stock", "taa_compliant": 1}
        unknown = {**good, "id": "BG-4K-VP44PRO", "taa_compliant": 0}
        self.assertIsNone(hard_mismatch(good, {}, "TAA 4x4 matrix"))
        self.assertEqual(hard_mismatch(unknown, {}, "TAA 4x4 matrix"),
                         "TAA compliance not verified on the official product list")

    def test_earc_receiver_does_not_select_soundbar_only_adapter(self):
        self.assertIsNotNone(hard_mismatch(
            {"id": "BG-8K-SA", "name": "eARC Audio to Soundbar Adapter", "category": "audio"},
            {"primary_fn": "converter"}, "TV eARC to my older AV receiver", ["audio extractor"],
        ))
        self.assertIsNone(hard_mismatch(
            {"id": "BG-8K-AE", "name": "eARC Audio to AV Receiver Adapter", "category": "audio"},
            {"primary_fn": "converter"}, "TV eARC to my older AV receiver", ["audio extractor"],
        ))

    def test_8k60_and_extension_distance_are_hard_requirements(self):
        self.assertEqual(requested_video("Need 8K60 video"), (True, False))
        product = {"id": "BG-EXH-8K50C", "name": "8K60 HDMI extender", "category": "extender",
                   "features": '["8K60"]', "max_distance_m": 50}
        interface = {"supports_8k": 1, "supports_4k": 1, "max_res": "8K60"}
        self.assertEqual(
            hard_mismatch(product, interface, "need 8K60 over 100 meters", ["extender"]),
            "insufficient extension distance",
        )

    def test_round3_wall_plate_and_integrated_kvm_routes(self):
        self.assertEqual(
            _find_matching_skus_for_flow_a(["extender"], {}, "Wall plate KVM, HDMI and USB-C, 200 feet"),
            ["BG-EXH-70UWP-W"],
        )
        self.assertEqual(
            _find_matching_skus_for_flow_a(["extender"], {}, "Dual-host USB 3.2 wall plate that extends over HDBaseT"),
            ["BG-USX-WP100BC"],
        )
        self.assertEqual(
            _find_matching_skus_for_flow_a(["extender"], {}, "Two USB-C laptops, one shared camera and two 4K screens, extended 300 feet"),
            ["BG-USX-B100CH"],
        )

    def test_round3_integrated_switcher_and_ptz_joystick(self):
        skus = _find_matching_skus_for_flow_a(
            ["controller"], {}, "One box that is both my video switcher and PTZ joystick, 4 cameras, VISCA over IP"
        )
        self.assertEqual(skus, ["BG-COMMANDER-ULTRAX", "BG-COMMANDER-ULTRA"])

    def test_round3_home_theater_and_six_display_matrix(self):
        home = _find_matching_skus_for_flow_a(
            ["matrix switcher", "audio converter"], {},
            "Home: 8K projector, 4K TV, bedroom TV, 4 sources, Control4, eARC, 80 feet",
        )
        self.assertEqual(home[0], "BG-8K-44MA")
        self.assertIn("BG-8K-AE", home)
        matrix = _find_matching_skus_for_flow_a(
            ["matrix switcher"], {}, "6 TVs, 2 sources, 4K, farthest 200 feet, need IR, Control4"
        )
        self.assertEqual(matrix[0], "BG-4K-88MA")

    def test_taa_room_dante_dsp_does_not_exclude_camera_and_matrix(self):
        skus = _find_matching_skus_for_flow_a(
            ["ptz cameras", "matrix switcher", "audio processor"], {},
            "TAA training room: 2 PTZ cameras, 4x4 matrix, 4 displays at 200 feet, Dante DSP",
        )
        self.assertIn("BG-AVENTO-4K", skus)
        self.assertIn("BG-4K-44MA", skus)
        self.assertNotIn("BG-4K-VP44PRO", skus)

    def test_catalog_wide_taa_request_uses_verified_flag(self):
        turn = run_chat_turn([], "Show all TAA products", {})
        self.assertTrue(turn["ready_to_search"])
        self.assertEqual(turn["_scenario_plan"]["requested_categories"], [])
        self.assertEqual(turn["_scenario_plan"]["flow"], "catalog_listing")
        self.assertTrue(_is_catalog_browse_request("Show all capture card products"))
        self.assertFalse(_is_catalog_browse_request("Recommend the best capture card for my setup"))
        skus = _find_matching_skus_for_flow_a([], {}, turn["search_query"])
        self.assertTrue(skus)
        conn = db.get_conn()
        try:
            flags = dict(conn.execute(
                f"SELECT id, taa_compliant FROM products WHERE id IN ({','.join('?' * len(skus))})",
                skus,
            ))
        finally:
            conn.close()
        self.assertEqual(set(flags), set(skus))
        self.assertTrue(all(value == 1 for value in flags.values()))

    def test_spanish_hdmi_extender_keeps_distance(self):
        question = "Necesito un extensor HDMI 4K para 80 metros."
        self.assertEqual(requested_distance_m(question), 80)
        self.assertIn("BG-EXH-100C6", _find_matching_skus_for_flow_a(["extensor HDMI"], {}, question))


if __name__ == "__main__":
    unittest.main()
