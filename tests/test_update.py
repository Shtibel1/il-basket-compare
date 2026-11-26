"""The single-city `update` pipeline (build.py) end to end, against a fake portal.

Template forks run `python -m pricecompare update` every day, so a crash here
leaves every fork on stale prices. These tests drive collect_chain/build/main
with in-memory price and promotion files instead of the network.
"""

import json
import logging
import os
import tempfile
import unittest
from unittest import mock

from pricecompare import build

REGION = {"name": "חדרה", "name_en": "Hadera", "city_codes": {"6500"}, "names": ["חדרה"]}
CHAIN_A = {"key": "alpha", "name": "אלפא", "portal": "fake"}
CHAIN_B = {"key": "beta", "name": "בטא", "portal": "fake"}

BAMBA = "7290000066318"
MILK = "7290004131074"


def price_file(*items):
    rows = "".join(
        f"<Item><ItemCode>{code}</ItemCode><ItemName>{name}</ItemName>"
        f"<ManufacturerName>יצרן</ManufacturerName><Quantity>80</Quantity><UnitQty>גרם</UnitQty>"
        f"<bIsWeighted>0</bIsWeighted><ItemPrice>{price}</ItemPrice></Item>"
        for code, name, price in items)
    return f"<Root><ChainId>1</ChainId><Items>{rows}</Items></Root>".encode("utf-8")


def promo_file(code, qty, total):
    return (
        "<Root><Promotions><Promotion><PromotionId>9</PromotionId>"
        f"<PromotionDescription>{qty} ב-{total}</PromotionDescription>"
        "<PromotionStartDate>2020-01-01</PromotionStartDate><PromotionStartHour>00:00:00</PromotionStartHour>"
        "<PromotionEndDate>2099-12-31</PromotionEndDate><PromotionEndHour>23:59:00</PromotionEndHour>"
        "<RewardType>1</RewardType><AdditionalRestrictions><AdditionalIsCoupon>0</AdditionalIsCoupon>"
        f"</AdditionalRestrictions><MinQty>{qty}</MinQty><DiscountedPrice>{total}</DiscountedPrice>"
        "<DiscountRate></DiscountRate><PromotionItems Count=\"1\">"
        f"<Item><ItemCode>{code}</ItemCode><ItemType>1</ItemType><IsGiftItem>0</IsGiftItem></Item>"
        "</PromotionItems><Clubs><ClubId>0</ClubId></Clubs></Promotion></Promotions></Root>"
    ).encode("utf-8")


def store(store_id, name, city="6500", address="הרצל 1"):
    return {"store_id": store_id, "name": name, "address": address, "city": city}


class FakeSource:
    """Stands in for a portal class from sources.py."""

    def __init__(self, chain, stores=(), prices=None, promos=None, fail=None):
        self.chain = chain
        self._stores = list(stores)
        self._prices = prices or {}
        self._promos = promos or {}
        self._fail = fail or set()

    def stores(self):
        if "stores" in self._fail:
            raise ConnectionError("portal is down")
        return self._stores

    def latest_price_files(self, store_ids):
        return {sid: (lambda data=data: data) for sid, data in self._prices.items() if sid in store_ids}

    def latest_promo_files(self, store_ids):
        if "promos" in self._fail:
            raise TimeoutError("promo listing timed out")
        return {sid: (lambda data=data: data) for sid, data in self._promos.items() if sid in store_ids}


def broken():
    raise ValueError("truncated gzip")


class CollectChainTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_keeps_region_stores_with_price_files(self):
        src = FakeSource(CHAIN_A, [store("1", "אלפא חדרה"), store("2", "אלפא נתניה", city="7400", address="")],
                         prices={"1": price_file((BAMBA, "במבה", "4.90")), "2": price_file((BAMBA, "במבה", "5.90"))},
                         promos={"1": promo_file(BAMBA, 3, "10")})
        region_stores, collected = build.collect_chain(src, REGION)
        self.assertEqual([s["store_id"] for s in region_stores], ["1"])
        self.assertEqual(len(collected), 1)
        st, items, deals = collected[0]
        self.assertEqual(st["store_id"], "1")
        self.assertEqual(items[0]["barcode"], BAMBA)
        self.assertEqual(items[0]["price"], 4.9)
        self.assertEqual(len(deals), 1)

    def test_region_matched_by_name_when_city_code_is_missing(self):
        src = FakeSource(CHAIN_A, [store("5", "אלפא חדרה מערב", city="")],
                         prices={"5": price_file((BAMBA, "במבה", "4.90"))})
        region_stores, collected = build.collect_chain(src, REGION)
        self.assertEqual(len(region_stores), 1)
        self.assertEqual(len(collected), 1)

    def test_store_without_price_file_is_listed_but_not_collected(self):
        src = FakeSource(CHAIN_A, [store("1", "א"), store("2", "ב")],
                         prices={"1": price_file((BAMBA, "במבה", "4.90"))})
        region_stores, collected = build.collect_chain(src, REGION)
        self.assertEqual(len(region_stores), 2)
        self.assertEqual([s["store_id"] for s, _, _ in collected], ["1"])

    def test_missing_promo_file_only_costs_the_deals(self):
        src = FakeSource(CHAIN_A, [store("1", "א")], prices={"1": price_file((BAMBA, "במבה", "4.90"))})
        _, collected = build.collect_chain(src, REGION)
        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0][2], [])

    def test_broken_promo_file_only_costs_the_deals(self):
        src = FakeSource(CHAIN_A, [store("1", "א")], prices={"1": price_file((BAMBA, "במבה", "4.90"))})
        src.latest_promo_files = lambda ids: {"1": broken}
        _, collected = build.collect_chain(src, REGION)
        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0][2], [])

    def test_failed_promo_listing_keeps_prices(self):
        src = FakeSource(CHAIN_A, [store("1", "א")], prices={"1": price_file((BAMBA, "במבה", "4.90"))},
                         fail={"promos"})
        _, collected = build.collect_chain(src, REGION)
        self.assertEqual(len(collected), 1)

    def test_broken_price_file_skips_only_that_branch(self):
        src = FakeSource(CHAIN_A, [store("1", "א"), store("2", "ב")],
                         prices={"2": price_file((BAMBA, "במבה", "4.90"))})
        files = src.latest_price_files(["2"])
        src.latest_price_files = lambda ids: {"1": broken, **files}
        region_stores, collected = build.collect_chain(src, REGION)
        self.assertEqual(len(region_stores), 2)
        self.assertEqual([s["store_id"] for s, _, _ in collected], ["2"])

    def test_unreachable_portal_returns_nothing_instead_of_raising(self):
        src = FakeSource(CHAIN_A, fail={"stores"})
        self.assertEqual(build.collect_chain(src, REGION), ([], []))

    def test_no_region_stores(self):
        src = FakeSource(CHAIN_A, [store("1", "אלפא נתניה", city="7400", address="")])
        self.assertEqual(build.collect_chain(src, REGION), ([], []))


class BuildAndMainTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "data.json")
        self.cfg = {"region": REGION, "chains": [CHAIN_A, CHAIN_B]}

    def run_with(self, sources):
        by_key = {s.chain["key"]: s for s in sources}
        with mock.patch.object(build, "source_for", lambda chain: by_key[chain["key"]]):
            build.main(self.out, self.cfg)
        with open(self.out, encoding="utf-8") as f:
            return json.load(f)

    def test_build_packs_every_chain_into_the_data_layout(self):
        a = FakeSource(CHAIN_A, [store("1", "אלפא חדרה")],
                       prices={"1": price_file((BAMBA, "במבה", "4.90"), (MILK, "חלב", "6.20"))},
                       promos={"1": promo_file(BAMBA, 3, "10")})
        b = FakeSource(CHAIN_B, [store("7", "בטא חדרה")], prices={"7": price_file((BAMBA, "במבה", "5.50"))})
        data = self.run_with([a, b])
        self.assertEqual(data["region"], "חדרה")
        self.assertEqual(data["chains"], {"alpha": "אלפא", "beta": "בטא"})
        self.assertEqual([s["id"] for s in data["stores"]], ["alpha-1", "beta-7"])
        # Bamba is priced by both stores, so it sorts first.
        self.assertEqual([p[0] for p in data["products"]], [BAMBA, MILK])
        self.assertEqual(data["prices"], [[0, 490, 1, 620], [0, 550]])
        self.assertEqual(len(data["promos"]), 1)
        self.assertEqual(data["sprices"], [[0, 0], []])

    def test_one_failing_portal_does_not_sink_the_update(self):
        a = FakeSource(CHAIN_A, fail={"stores"})
        b = FakeSource(CHAIN_B, [store("7", "בטא חדרה")], prices={"7": price_file((BAMBA, "במבה", "5.50"))})
        data = self.run_with([a, b])
        self.assertEqual([s["id"] for s in data["stores"]], ["beta-7"])

    def test_branch_without_todays_file_keeps_yesterdays_prices(self):
        a = FakeSource(CHAIN_A, [store("1", "א"), store("2", "ב")],
                       prices={"1": price_file((BAMBA, "במבה", "4.90")), "2": price_file((MILK, "חלב", "6.20"))})
        b = FakeSource(CHAIN_B)
        self.run_with([a, b])
        a._prices = {"1": price_file((BAMBA, "במבה", "4.50"))}  # store 2's file isn't out yet
        data = self.run_with([a, b])
        ids = [s["id"] for s in data["stores"]]
        self.assertEqual(sorted(ids), ["alpha-1", "alpha-2"])
        codes = [p[0] for p in data["products"]]
        fresh = dict(zip(ids, data["prices"]))
        self.assertEqual(fresh["alpha-1"], [codes.index(BAMBA), 450])
        self.assertEqual(fresh["alpha-2"], [codes.index(MILK), 620])

    def test_no_stores_at_all_keeps_the_previous_file(self):
        with open(self.out, "w", encoding="utf-8") as f:
            f.write('{"keep": true}')
        sources = {"alpha": FakeSource(CHAIN_A, fail={"stores"}), "beta": FakeSource(CHAIN_B, fail={"stores"})}
        with mock.patch.object(build, "source_for", lambda chain: sources[chain["key"]]):
            with self.assertRaises(SystemExit) as ctx:
                build.main(self.out, self.cfg)
        self.assertEqual(ctx.exception.code, 1)
        with open(self.out, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"keep": True})


if __name__ == "__main__":
    unittest.main()
