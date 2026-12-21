"""美站延误分流的门槛与缺项检查。"""

from unittest import TestCase

from safecoder_harness.adapters.us_delay import route_delay


class TestUSDelay(TestCase):
    def test_review_thresholds(self):
        for fulfillment in ("SELLER", "TIKTOK_SHIPPING"):
            for electronic, cents, expected in (
                (True, 6000, "CHECK_PLATFORM"),
                (True, 6001, "SELLER_REVIEW_2D"),
                (True, 10000, "SELLER_REVIEW_2D"),
                (True, 10001, "SELLER_REVIEW_4D"),
                (False, 10000, "CHECK_PLATFORM"),
                (False, 10001, "SELLER_REVIEW_4D"),
            ):
                with self.subTest(fulfillment=fulfillment, electronic=electronic, cents=cents):
                    actual = route_delay(
                        market="US", status="IN_TRANSIT", fulfillment=fulfillment,
                        days_past_eta=6, electronic=electronic, usd_cents=cents,
                    )
                    self.assertEqual(actual, expected)

    def test_routes_without_price_or_category(self):
        order = dict(market="US", status="IN_TRANSIT")
        self.assertEqual(route_delay(**order, fulfillment="FBT"), "PLATFORM_SUPPORT")
        for days in (0, 5):
            self.assertEqual(
                route_delay(**order, fulfillment="SELLER", days_past_eta=days),
                "CHECK_TRACKING",
            )
        self.assertEqual(route_delay(**order, fulfillment="SELLER", days_past_eta=6), "MANUAL")

    def test_missing_or_invalid_fields(self):
        order = dict(market="US", status="IN_TRANSIT", fulfillment="SELLER",
                     days_past_eta=7, electronic=True, usd_cents=6000)
        self.assertEqual(route_delay(**order), "CHECK_PLATFORM")
        for field, values in {
            "market": ("GB",), "status": ("DELIVERED",), "fulfillment": ("UNKNOWN", []),
            "days_past_eta": (True, -1, 6.0), "electronic": (1, 0, "false"),
            "usd_cents": (True, 0, -1, 6000.0, "6000"),
        }.items():
            for value in (None, *values):
                with self.subTest(field=field, value=value):
                    self.assertEqual(route_delay(**{**order, field: value}), "MANUAL")
        self.assertEqual(route_delay(), "MANUAL")
        self.assertEqual(route_delay(**{**order, "market": "UK", "fulfillment": "FBT"}), "MANUAL")
