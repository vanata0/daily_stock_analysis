# -*- coding: utf-8 -*-
"""
Tests for fundamental adapter helpers.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from data_provider.fundamental_adapter import (
    AkshareFundamentalAdapter,
    _build_dividend_payload,
    _extract_latest_row,
    _parse_dividend_plan_to_per_share,
)


class TestFundamentalAdapter(unittest.TestCase):
    def test_parse_dividend_plan_to_per_share_supports_cn_patterns(self) -> None:
        self.assertAlmostEqual(_parse_dividend_plan_to_per_share("10派3元(含税)"), 0.3, places=6)
        self.assertAlmostEqual(_parse_dividend_plan_to_per_share("每10股派发2.5元"), 0.25, places=6)
        self.assertAlmostEqual(_parse_dividend_plan_to_per_share("每股派0.8元"), 0.8, places=6)
        self.assertIsNone(_parse_dividend_plan_to_per_share("仅送股，不现金分红"))

    def test_extract_latest_row_returns_none_when_code_mismatch(self) -> None:
        df = pd.DataFrame(
            {
                "股票代码": ["600000", "000001"],
                "值": [1, 2],
            }
        )
        row = _extract_latest_row(df, "600519")
        self.assertIsNone(row)

    def test_extract_latest_row_fallback_when_no_code_column(self) -> None:
        df = pd.DataFrame({"值": [1, 2]})
        row = _extract_latest_row(df, "600519")
        self.assertIsNotNone(row)
        self.assertEqual(row["值"], 1)

    def test_dragon_tiger_no_match_with_code_column_is_ok(self) -> None:
        adapter = AkshareFundamentalAdapter()
        df = pd.DataFrame(
            {
                "股票代码": ["600000"],
                "日期": ["2026-01-01"],
            }
        )
        with patch.object(adapter, "_call_df_candidates", return_value=(df, "stock_lhb_stock_statistic_em", [])):
            result = adapter.get_dragon_tiger_flag("600519")
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["is_on_list"])
        self.assertEqual(result["recent_count"], 0)

    def test_dragon_tiger_match_is_ok(self) -> None:
        adapter = AkshareFundamentalAdapter()
        today = pd.Timestamp.now().strftime("%Y-%m-%d")
        df = pd.DataFrame(
            {
                "股票代码": ["600519"],
                "日期": [today],
            }
        )
        with patch.object(adapter, "_call_df_candidates", return_value=(df, "stock_lhb_stock_statistic_em", [])):
            result = adapter.get_dragon_tiger_flag("600519")
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["is_on_list"])
        self.assertGreaterEqual(result["recent_count"], 1)

    def test_fundamental_bundle_includes_financial_report_and_dividend_payload(self) -> None:
        adapter = AkshareFundamentalAdapter()
        now = datetime.now()
        within_ttm = (now - timedelta(days=30)).strftime("%Y-%m-%d")
        future_day = (now + timedelta(days=10)).strftime("%Y-%m-%d")
        old_day = (now - timedelta(days=500)).strftime("%Y-%m-%d")
        fin_df = pd.DataFrame(
            {
                "股票代码": ["600519"],
                "报告期": [within_ttm],
                "营业总收入": [1000.0],
                "归母净利润": [300.0],
                "经营活动产生的现金流量净额": [500.0],
                "净资产收益率": [18.2],
                "营业收入同比": [12.0],
                "净利润同比": [9.5],
            }
        )
        dividend_df = pd.DataFrame(
            {
                "股票代码": ["600519", "600519", "600519", "600519"],
                "除息日": [within_ttm, within_ttm, future_day, old_day],
                "分配方案": ["10派3元(含税)", "10派3元(含税)", "10派5元", "10派1元"],
            }
        )

        # 按接口名分派而不是按调用次序：业绩报表 / 十大股东那几路是按报告期逐个回退的，
        # 用 side_effect 序列会让「回退几期」这种实现细节把测试钉死。
        responses = {
            "stock_financial_abstract": (fin_df, "stock_financial_abstract", []),
            "stock_fhps_detail_em": (dividend_df, "stock_fhps_detail_em", []),
        }

        def fake_call_df_candidates(candidates, **kwargs):
            return responses.get(candidates[0][0], (None, None, []))

        with patch.object(
            adapter,
            "_call_df_candidates",
            side_effect=fake_call_df_candidates,
        ):
            result = adapter.get_fundamental_bundle("600519")

        financial_report = result["earnings"].get("financial_report", {})
        self.assertEqual(financial_report.get("report_date"), within_ttm)
        self.assertEqual(financial_report.get("revenue"), 1000.0)
        self.assertEqual(financial_report.get("net_profit_parent"), 300.0)
        self.assertEqual(financial_report.get("operating_cash_flow"), 500.0)
        self.assertEqual(financial_report.get("roe"), 18.2)

        dividend_payload = result["earnings"].get("dividend", {})
        events = dividend_payload.get("events", [])
        self.assertEqual(len(events), 2)  # duplicate + future day filtered
        self.assertEqual(dividend_payload.get("ttm_event_count"), 1)
        self.assertAlmostEqual(dividend_payload.get("ttm_cash_dividend_per_share"), 0.3, places=6)

    def test_build_dividend_payload_returns_empty_when_code_not_matched(self) -> None:
        now = datetime.now().strftime("%Y-%m-%d")
        df = pd.DataFrame(
            {
                "股票代码": ["000001"],
                "除息日": [now],
                "分配方案": ["10派3元(含税)"],
            }
        )

        payload = _build_dividend_payload(df, stock_code="600519")
        self.assertEqual(payload, {})

    def test_build_dividend_payload_skips_after_tax_plan(self) -> None:
        now = datetime.now().strftime("%Y-%m-%d")
        df = pd.DataFrame(
            {
                "股票代码": ["600519"],
                "除息日": [now],
                "分配方案": ["10派3元(税后)"],
            }
        )

        payload = _build_dividend_payload(df, stock_code="600519")
        self.assertEqual(payload, {})

    def test_build_dividend_payload_ttm_window_boundary(self) -> None:
        now = datetime.now()
        day_365 = (now - timedelta(days=365)).strftime("%Y-%m-%d")
        day_366 = (now - timedelta(days=366)).strftime("%Y-%m-%d")
        df = pd.DataFrame(
            {
                "股票代码": ["600519", "600519"],
                "除息日": [day_365, day_366],
                "分配方案": ["10派3元(含税)", "10派5元(含税)"],
            }
        )

        payload = _build_dividend_payload(df, stock_code="600519")
        self.assertEqual(payload.get("ttm_event_count"), 1)
        self.assertAlmostEqual(payload.get("ttm_cash_dividend_per_share"), 0.3, places=6)


class TestFundamentalBundleEarningsFallback(unittest.TestCase):
    """业绩预告/快报是自愿披露，缺失时 earnings 必须由业绩报表兜底。

    回归的是这条链路：earnings 为空 -> 基本面块 partial -> 运行诊断报「部分降级」。
    """

    @staticmethod
    def _yjbb_row() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "股票代码": ["600519"],
                "每股收益": [21.76],
                "营业总收入-营业总收入": [54702912385.23],
                "营业总收入-同比增长": [6.34],
                "净利润-净利润": [27242512886.45],
                "净利润-同比增长": [1.47],
                "净资产收益率": [10.57],
                "销售毛利率": [89.76],
                "最新公告日期": ["2026-04-25"],
            }
        )

    def _run_bundle(self, responses):
        adapter = AkshareFundamentalAdapter()

        def fake_call_df_candidates(candidates, **kwargs):
            return responses.get(candidates[0][0], (None, None, []))

        with patch.object(
            adapter,
            "_call_df_candidates",
            side_effect=fake_call_df_candidates,
        ), patch.object(adapter, "_merge_bundle_kpl", return_value=None):
            return adapter.get_fundamental_bundle("600519")

    def test_earnings_falls_back_to_yjbb_when_forecast_and_quick_are_absent(self) -> None:
        result = self._run_bundle({"stock_yjbb_em": (self._yjbb_row(), "stock_yjbb_em", [])})

        financial_report = result["earnings"].get("financial_report", {})
        self.assertEqual(financial_report.get("eps"), 21.76)
        self.assertEqual(financial_report.get("net_profit_parent"), 27242512886.45)
        self.assertEqual(financial_report.get("net_profit_yoy"), 1.47)
        self.assertEqual(financial_report.get("revenue"), 54702912385.23)
        self.assertEqual(financial_report.get("gross_margin"), 89.76)
        self.assertIn("earnings_report:stock_yjbb_em", result["source_chain"])

    def test_yjbb_does_not_overwrite_fields_from_financial_abstract(self) -> None:
        fin_df = pd.DataFrame(
            {
                "股票代码": ["600519"],
                "报告期": ["2026-03-31"],
                "营业总收入": [1000.0],
                "归母净利润": [300.0],
                "经营活动产生的现金流量净额": [500.0],
                "净资产收益率": [18.2],
            }
        )
        result = self._run_bundle({
            "stock_financial_abstract": (fin_df, "stock_financial_abstract", []),
            "stock_yjbb_em": (self._yjbb_row(), "stock_yjbb_em", []),
        })

        financial_report = result["earnings"].get("financial_report", {})
        # 财务指标那一路先写入的字段保留
        self.assertEqual(financial_report.get("revenue"), 1000.0)
        self.assertEqual(financial_report.get("net_profit_parent"), 300.0)
        self.assertEqual(financial_report.get("operating_cash_flow"), 500.0)
        self.assertEqual(financial_report.get("roe"), 18.2)
        # 业绩报表只补它没有的字段
        self.assertEqual(financial_report.get("eps"), 21.76)
        self.assertEqual(financial_report.get("gross_margin"), 89.76)

    def test_forecast_is_used_only_when_earnings_still_empty(self) -> None:
        forecast_df = pd.DataFrame({"股票代码": ["600519"], "预告": ["预增"]})
        result = self._run_bundle({"stock_yjyg_em": (forecast_df, "stock_yjyg_em", [])})

        self.assertEqual(result["earnings"].get("forecast_summary"), "预增")
        self.assertIn("earnings_forecast:stock_yjyg_em", result["source_chain"])


class TestDfCache(unittest.TestCase):
    def setUp(self) -> None:
        AkshareFundamentalAdapter._df_cache.clear()

    def tearDown(self) -> None:
        AkshareFundamentalAdapter._df_cache.clear()

    def test_market_wide_table_is_fetched_once_and_reused(self) -> None:
        adapter = AkshareFundamentalAdapter()
        df = pd.DataFrame({"股票代码": ["600519"], "每股收益": [21.76]})
        fake_ak = type("FakeAk", (), {})()
        calls = []

        def fake_endpoint(**kwargs):
            calls.append(kwargs)
            return df

        fake_ak.stock_yjbb_em = fake_endpoint

        with patch.dict("sys.modules", {"akshare": fake_ak}):
            first, _, _ = adapter._call_df_candidates([("stock_yjbb_em", {"date": "20260331"})])
            second, _, _ = AkshareFundamentalAdapter()._call_df_candidates(
                [("stock_yjbb_em", {"date": "20260331"})]
            )

        self.assertEqual(len(calls), 1, "同一报告期的全市场表应只拉取一次")
        self.assertIs(first, second)

    def test_different_periods_are_cached_separately(self) -> None:
        adapter = AkshareFundamentalAdapter()
        fake_ak = type("FakeAk", (), {})()
        calls = []

        def fake_endpoint(**kwargs):
            calls.append(kwargs)
            return pd.DataFrame({"股票代码": ["600519"], "date": [kwargs.get("date")]})

        fake_ak.stock_yjbb_em = fake_endpoint

        with patch.dict("sys.modules", {"akshare": fake_ak}):
            adapter._call_df_candidates([("stock_yjbb_em", {"date": "20260331"})])
            adapter._call_df_candidates([("stock_yjbb_em", {"date": "20251231"})])

        self.assertEqual(len(calls), 2)

    def test_expired_entry_is_refetched(self) -> None:
        adapter = AkshareFundamentalAdapter()
        fake_ak = type("FakeAk", (), {})()
        calls = []

        def fake_endpoint(**kwargs):
            calls.append(kwargs)
            return pd.DataFrame({"股票代码": ["600519"]})

        fake_ak.stock_yjbb_em = fake_endpoint

        with patch.dict("sys.modules", {"akshare": fake_ak}):
            adapter._call_df_candidates([("stock_yjbb_em", {"date": "20260331"})])
            with patch.object(AkshareFundamentalAdapter, "_DF_CACHE_TTL_SECONDS", -1):
                adapter._call_df_candidates([("stock_yjbb_em", {"date": "20260331"})])

        self.assertEqual(len(calls), 2)

    def test_cached_market_table_is_filtered_per_stock(self) -> None:
        """缓存键不含股票代码：缓存的必须是原始全市场表，否则第二只票会读到第一只的行。"""
        market_df = pd.DataFrame({"股票代码": ["600519", "000001"], "每股收益": [21.76, 1.0]})
        fake_ak = type("FakeAk", (), {})()
        calls = []

        def fake_endpoint(**kwargs):
            calls.append(kwargs)
            return market_df

        fake_ak.stock_yjbb_em = fake_endpoint
        candidates = [("stock_yjbb_em", {"date": "20260630"})]

        with patch.dict("sys.modules", {"akshare": fake_ak}):
            first, _, _ = AkshareFundamentalAdapter()._call_df_candidates(candidates, stock_code="600519")
            second, _, _ = AkshareFundamentalAdapter()._call_df_candidates(candidates, stock_code="000001")
            missing, source, errors = AkshareFundamentalAdapter()._call_df_candidates(
                candidates, stock_code="300750"
            )

        self.assertEqual(len(calls), 1)
        self.assertEqual(first["每股收益"].tolist(), [21.76])
        self.assertEqual(second["每股收益"].tolist(), [1.0])
        self.assertIsNone(missing)
        self.assertIsNone(source)
        self.assertEqual(errors, [])

    def test_capital_flow_bypasses_cache(self) -> None:
        """资金流盘中实时变化：个股与板块两路每次都直连接口，也不写入缓存。"""
        fake_ak = type("FakeAk", (), {})()
        calls = []

        def individual(**kwargs):
            calls.append("stock")
            return pd.DataFrame({"日期": ["2026-09-30"], "主力净流入-净额": [float(len(calls))]})

        def sector_rank(**kwargs):
            calls.append("sector")
            return pd.DataFrame({"名称": ["行业A"], "今日主力净流入-净额": [100.0]})

        fake_ak.stock_individual_fund_flow = individual
        fake_ak.stock_sector_fund_flow_rank = sector_rank
        adapter = AkshareFundamentalAdapter()

        with patch.dict("sys.modules", {"akshare": fake_ak}), \
                patch.object(AkshareFundamentalAdapter, "_get_capital_flow_kpl", return_value=None), \
                patch.object(AkshareFundamentalAdapter, "_get_capital_flow_mairui", return_value=None):
            first = adapter.get_capital_flow("600519")
            second = adapter.get_capital_flow("600519")

        self.assertEqual(calls, ["stock", "sector", "stock", "sector"])
        self.assertEqual(first["stock_flow"]["main_net_inflow"], 1.0)
        self.assertEqual(second["stock_flow"]["main_net_inflow"], 3.0)
        self.assertEqual(AkshareFundamentalAdapter._df_cache, {})


if __name__ == "__main__":
    unittest.main()
