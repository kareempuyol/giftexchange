"""物流免 key 兜底（快递100 公开接口）单元测试。"""
import pytest

from wxcloudrun import helpers


class TestCarrierMapping:
    def test_known_carriers(self):
        assert helpers._kuaidi100_code("韵达") == "yunda"
        assert helpers._kuaidi100_code("韵达快递") == "yunda"
        assert helpers._kuaidi100_code("yunda") == "yunda"
        assert helpers._kuaidi100_code("YUNDA") == "yunda"
        assert helpers._kuaidi100_code("中通") == "zhongtong"
        assert helpers._kuaidi100_code("顺丰速运") == "shunfeng"
        assert helpers._kuaidi100_code("京东物流") == "jd"

    def test_unknown_carrier(self):
        assert helpers._kuaidi100_code("火星快递") == ""
        assert helpers._kuaidi100_code("") == ""
        assert helpers._kuaidi100_code(None) == ""


class TestFreeQuery:
    def test_success(self, monkeypatch):
        monkeypatch.setattr(
            helpers,
            "_kuaidi100_http_query",
            lambda code, num: {
                "message": "ok",
                "status": "200",
                "state": "1",
                "data": [
                    {"time": "2026-11-28 09:00:00", "context": "【杭州转运中心】已收入"},
                    {"time": "2026-11-27 20:00:00", "context": "【杭州】已揽收"},
                ],
            },
        )
        ok, summary, detail = helpers._query_kuaidi100_free("韵达", "313141616686838")
        assert ok is True
        assert "已收入" in summary
        assert detail == ""

    def test_no_data_is_distinct_from_failure(self, monkeypatch):
        """接口正常但还没轨迹 → detail 必须是 'no tracking data'（前端给友好文案）"""
        monkeypatch.setattr(
            helpers,
            "_kuaidi100_http_query",
            lambda code, num: {"message": "ok", "status": "200", "data": [{"context": "查无结果"}]},
        )
        ok, summary, detail = helpers._query_kuaidi100_free("韵达", "313141616686838")
        assert ok is False
        assert summary == ""
        assert detail == "no tracking data"

    def test_empty_data(self, monkeypatch):
        monkeypatch.setattr(helpers, "_kuaidi100_http_query", lambda code, num: {"message": "ok", "data": []})
        ok, _, detail = helpers._query_kuaidi100_free("韵达", "1")
        assert ok is False and detail == "no tracking data"

    def test_api_error(self, monkeypatch):
        monkeypatch.setattr(
            helpers, "_kuaidi100_http_query", lambda code, num: {"message": "key缺失", "returnCode": "701"}
        )
        ok, _, detail = helpers._query_kuaidi100_free("韵达", "1")
        assert ok is False
        assert "key缺失" in detail

    def test_unknown_carrier_skips_call(self, monkeypatch):
        called = {"n": 0}

        def spy(code, num):
            called["n"] += 1
            return {"message": "ok"}

        monkeypatch.setattr(helpers, "_kuaidi100_http_query", spy)
        ok, _, detail = helpers._query_kuaidi100_free("火星快递", "1")
        assert ok is False
        assert called["n"] == 0, "承运商无法识别时不应发起外呼"
        assert "unknown carrier" in detail


class TestContextCleaning:
    def test_strips_marketing_tail(self):
        raw = "上海市浦东新区洋泾公司 已揽收（如遇物流问题无需找商家/平台，拨打专属电话：021-60382826）"
        cleaned = helpers._clean_tracking_context(raw)
        assert cleaned == "上海市浦东新区洋泾公司 已揽收"

    def test_keeps_normal_context(self):
        raw = "【杭州转运中心】已收入"
        assert helpers._clean_tracking_context(raw) == raw


class TestDegradationCopy:
    def test_no_data_message(self):
        msg = helpers.tracking_degradation_copy("no tracking data")
        assert msg == helpers.TRACKING_NO_DATA_MSG
        assert "揽收" in msg

    def test_failure_message(self):
        assert helpers.tracking_degradation_copy("TimeoutError: x") == helpers.TRACKING_QUERY_FAILED_MSG


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
