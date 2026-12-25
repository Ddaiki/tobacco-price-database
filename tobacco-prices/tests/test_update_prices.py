"""読み取りと、載せる前の確認のテスト。実行: python -m unittest discover -s tobacco-prices/tests"""
import copy
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import update_prices as up


def box(*rows):
    return [e for r in rows for e in r]


def h(y, x0, x1):
    return ("h", x0, y, x1, y)


def v(x, y0, y1):
    return ("v", x, y0, x, y1)


def word(x, y, text):
    return (x, y - 5, x + 6 * len(text), y + 5, text)


class NestedNameTable(unittest.TestCase):
    """「ラーク」→「・メンソール」→「・1」のように、名称の欄が入れ子で分かれた表"""

    # 大きな列: 区分 | 名称 | 製品の区分 | 製造国 | 定価
    XS = [50, 120, 360, 440, 510, 580]

    def table(self, last_price="600円"):
        words = [word(60, 110, "区分"), word(200, 110, "名称"), word(370, 110, "製品の区分"),
                 word(450, 110, "製造国"), word(520, 110, "定価"),
                 word(55, 150, "紙巻たばこ"), word(130, 150, "ラーク"),
                 word(210, 140, "・メンソール"), word(300, 130, "・1"), word(300, 150, "・5"),
                 word(210, 170, "・クラシック")]
        for y, price in ((130, "580円"), (150, "590円"), (170, last_price)):
            words += [word(370, y, "20本入"), word(450, y, "日本"), word(520, y, price)]
        edges = box([v(x, 100, 180) for x in self.XS],
                    [h(y, 50, 580) for y in (100, 120, 180)],
                    [v(200, 120, 180), v(290, 120, 160), h(160, 200, 580), h(140, 290, 580)])
        return words, edges

    def test_reads_every_row(self):
        rows, problems, _ = up.parse_table_by_position(*self.table(), "2026-12-25")
        self.assertEqual(problems, [])
        self.assertEqual([(r["name"], r["price"]) for r in rows],
                         [("ラーク・メンソール・1", 580), ("ラーク・メンソール・5", 590),
                          ("ラーク・クラシック", 600)])

    def test_unreadable_price_is_reported(self):
        rows, problems, _ = up.parse_table_by_position(*self.table("―"), "2026-12-25")
        self.assertEqual((len(rows), len(problems)), (2, 1))


class HoldBack(unittest.TestCase):
    def setUp(self):
        self.data = {"updated_at": "", "products": []}
        self.data, n, why = up.apply_pdf(self.data, [self.item(500, "2026-01-10")], [], "a.pdf")
        self.assertEqual((n, why), (1, []))

    @staticmethod
    def item(price, day, old=None, name="見本"):
        return {"category": "紙巻たばこ", "name": name, "product_type": "20本入",
                "country": "日本", "price": price, "old_price": old, "date": day}

    def assert_held(self, products, problems=()):
        before = copy.deepcopy(self.data)
        after, changed, reasons = up.apply_pdf(self.data, products, list(problems), "b.pdf")
        self.assertTrue(reasons)
        self.assertEqual((after, changed), (before, 0))
        self.assertNotIn("b.pdf", up.get_processed_pdfs(after))  # 次の回にまた読む

    def test_matching_current_price_is_merged(self):
        after, changed, why = up.apply_pdf(self.data, [self.item(550, "2026-04-01", 500)], [], "b.pdf")
        self.assertEqual((changed, why, after["products"][0]["current_price"]), (1, [], 550))

    def test_mismatched_current_price_holds_whole_announcement(self):
        self.assert_held([self.item(550, "2026-04-01", 480), self.item(300, "2026-04-01", name="別の品")])

    def test_unreadable_row_holds_whole_announcement(self):
        self.assert_held([self.item(300, "2026-04-01", name="別の品")], ["定価=''"])

    def test_empty_announcement_is_held(self):
        self.assert_held([])

    def test_future_price_waits_for_its_date(self):
        year = date.today().year + 1
        after, _, _ = up.apply_pdf(self.data, [self.item(550, f"{year}-04-01", 500)], [], "b.pdf")
        self.assertEqual(after["products"][0]["current_price"], 500)


if __name__ == "__main__":
    unittest.main()
