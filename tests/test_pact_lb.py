import unittest
from unittest.mock import patch

from algorithms.pact_lb import (
    select_backend,
    select_backend_with_details,
    _trend_percent,
    HEALTHY,
    DEGRADED,
    UNHEALTHY,
)


IP3 = "10.0.0.3"
IP4 = "10.0.0.4"
IP5 = "10.0.0.5"


def make_metrics(
    rtts=None,
    losses=None,
    states=None,
    timestamps=None,
    histories=None,
    probe_ok=None,
    smtp_ok=None,
):
    rtts = rtts or {IP3: 10, IP4: 10, IP5: 10}
    losses = losses or {IP3: 0, IP4: 0, IP5: 0}
    states = states or {
        IP3: HEALTHY,
        IP4: HEALTHY,
        IP5: HEALTHY,
    }
    timestamps = timestamps or {IP3: 100, IP4: 100, IP5: 100}
    histories = histories or {
        IP3: [10, 10, 10, 10, 10, 10],
        IP4: [10, 10, 10, 10, 10, 10],
        IP5: [10, 10, 10, 10, 10, 10],
    }
    probe_ok = probe_ok or {IP3: True, IP4: True, IP5: True}

    result = {}

    for ip in (IP3, IP4, IP5):
        result[ip] = {
            "rtt_ms": rtts[ip],
            "rtt_ewma": rtts[ip],
            "loss_pct": losses[ip],
            "state": states[ip],
            "ts": timestamps[ip],
            "rtt_history": histories[ip],
            "probe_ok": probe_ok[ip],
        }
        if smtp_ok is not None:
            result[ip]["smtp_ok"] = smtp_ok[ip]

    return result


class TestPACTLoadBalancer(unittest.TestCase):

    def test_01_equal_servers_rotate(self):
        """Các server tương đương được xoay vòng khi điểm bằng nhau."""
        metrics = make_metrics()
        counts = {IP3: 0, IP4: 0, IP5: 0}
        weights = {IP3: 1, IP4: 1, IP5: 1}

        first = select_backend(
            metrics, counts, weights, now=100, tie_cursor=0
        )
        second = select_backend(
            metrics, counts, weights, now=100, tie_cursor=1
        )

        self.assertEqual(first, IP3)
        self.assertEqual(second, IP4)

    def test_02_rtt_spike_avoids_slow_server(self):
        """Server có RTT tăng đột biến không được ưu tiên."""
        metrics = make_metrics(
            rtts={IP3: 100, IP4: 10, IP5: 10},
            histories={
                IP3: [10, 10, 10, 10, 10, 100],
                IP4: [10, 10, 10, 10, 10, 10],
                IP5: [10, 10, 10, 10, 10, 10],
            },
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertNotEqual(selected, IP3)

    def test_03_loss_50_percent_degraded_is_penalized(self):
        """Server Loss 50% ở trạng thái degraded bị phạt."""
        metrics = make_metrics(
            losses={IP3: 50, IP4: 0, IP5: 0},
            states={
                IP3: DEGRADED,
                IP4: HEALTHY,
                IP5: HEALTHY,
            },
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertNotEqual(selected, IP3)

    def test_04_unhealthy_server_is_excluded(self):
        """Server unhealthy không được chọn."""
        metrics = make_metrics(
            rtts={IP3: 1, IP4: 10, IP5: 10},
            states={
                IP3: UNHEALTHY,
                IP4: HEALTHY,
                IP5: HEALTHY,
            },
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertIn(selected, (IP4, IP5))

    def test_05_stale_metrics_use_weighted_lc_fallback(self):
        """Metrics quá 3 giây kích hoạt Weighted LC."""
        metrics = make_metrics(
            timestamps={IP3: 90, IP4: 90, IP5: 90}
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 5, IP5: 10},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertEqual(selected, IP3)

    def test_06_scores_within_five_percent_rotate(self):
        """Các server có Score chênh dưới 5% được xoay vòng."""
        metrics = make_metrics()
        counts = {IP3: 0, IP4: 0, IP5: 0}
        weights = {IP3: 1, IP4: 1, IP5: 1}

        with patch(
            "algorithms.pact_lb._calculate_scores",
            return_value={IP3: 1.00, IP4: 1.04, IP5: 1.50},
        ):
            first = select_backend(
                metrics, counts, weights, now=100, tie_cursor=0
            )
            second = select_backend(
                metrics, counts, weights, now=100, tie_cursor=1
            )

        self.assertEqual(first, IP3)
        self.assertEqual(second, IP4)

    def test_07_weighted_lc_respects_3_2_1_weights(self):
        """Weighted LC chọn server có active_conn / weight thấp nhất."""
        metrics = make_metrics(
            timestamps={IP3: 90, IP4: 90, IP5: 90}
        )
        counts = {IP3: 6, IP4: 3, IP5: 2}
        weights = {IP3: 3, IP4: 2, IP5: 1}

        selected = select_backend(
            metrics, counts, weights, now=100, tie_cursor=0
        )

        # Tỷ lệ lần lượt: 2.0, 1.5, 2.0 -> chọn h4.
        self.assertEqual(selected, IP4)

    def test_08_flood_load_shifts_selection(self):
        """Khi một server bị tăng tải, lựa chọn chuyển sang server khác."""
        metrics = make_metrics()
        weights = {IP3: 1, IP4: 1, IP5: 1}

        before_flood = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            weights,
            now=100,
            tie_cursor=0,
        )

        after_flood = select_backend(
            metrics,
            {IP3: 20, IP4: 0, IP5: 0},
            weights,
            now=100,
            tie_cursor=0,
        )

        self.assertEqual(before_flood, IP3)
        self.assertIn(after_flood, (IP4, IP5))
        self.assertNotEqual(after_flood, IP3)

    def test_09_all_servers_unhealthy_returns_none(self):
        """Không có server đủ điều kiện thì trả về None."""
        metrics = make_metrics(
            states={
                IP3: UNHEALTHY,
                IP4: UNHEALTHY,
                IP5: UNHEALTHY,
            }
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertIsNone(selected)

    def test_10_insufficient_trend_samples(self):
        """Thiếu mẫu lịch sử thì Trend tạm thời bằng 0."""
        item = {
            "rtt_ms": 20,
            "rtt_ewma": 20,
            "rtt_history": [10, 12, 15],
        }

        self.assertEqual(_trend_percent(item), 0.0)

    def test_11_lost_probe_packet_keeps_pact(self):
        """Mat 1 goi probe (Loss) khong kich hoat fallback; server loss cao bi phat."""
        metrics = make_metrics(
            probe_ok={IP3: False, IP4: True, IP5: True},
            losses={IP3: 50, IP4: 0, IP5: 0},
            states={IP3: DEGRADED, IP4: HEALTHY, IP5: HEALTHY},
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 4, IP5: 8},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertNotEqual(selected, IP3)

    def test_12_degraded_server_remains_selectable(self):
        """Degraded vẫn nằm trong danh sách có thể được chọn."""
        metrics = make_metrics(
            states={
                IP3: DEGRADED,
                IP4: UNHEALTHY,
                IP5: UNHEALTHY,
            }
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertEqual(selected, IP3)


    def test_12b_k2_flooded_heavy_server_avoided(self):
        """K2 (W=3:2:1): h3 bi flood (RTT cao, Loss 70%, mat probe) khong duoc chon du W lon."""
        metrics = make_metrics(
            rtts={IP3: 30, IP4: 1, IP5: 1},
            losses={IP3: 70, IP4: 0, IP5: 0},
            states={IP3: DEGRADED, IP4: HEALTHY, IP5: HEALTHY},
            probe_ok={IP3: False, IP4: True, IP5: True},
        )
        for cursor in range(6):
            selected = select_backend(
                metrics,
                {IP3: 0, IP4: 3, IP5: 2},
                {IP3: 3, IP4: 2, IP5: 1},
                now=100,
                tie_cursor=cursor,
            )
            self.assertNotEqual(selected, IP3)


class TestPACTLoadBalancerDetails(unittest.TestCase):

    def test_13_details_pact_selection_and_scores(self):
        """Metrics hợp lệ phải trả về PACT cùng Score và backend được chọn."""
        metrics = make_metrics(
            rtts={IP3: 50, IP4: 10, IP5: 20}
        )

        result = select_backend_with_details(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
            tie_cursor=0,
        )

        self.assertEqual(result["method"], "PACT")
        self.assertEqual(result["selected"], IP4)
        self.assertEqual(set(result["scores"]), {IP3, IP4, IP5})
        self.assertEqual(result["states"][IP3], HEALTHY)
        self.assertEqual(result["eligible"], [IP3, IP4, IP5])

    def test_14_details_stale_metrics_weighted_lc_fallback(self):
        """Metrics cũ phải fallback Weighted LC và không trả Score cũ."""
        metrics = make_metrics(
            timestamps={IP3: 90, IP4: 90, IP5: 90}
        )

        result = select_backend_with_details(
            metrics,
            {IP3: 0, IP4: 5, IP5: 10},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertEqual(result["method"], "Weighted LC")
        self.assertEqual(result["selected"], IP3)
        self.assertEqual(result["scores"], {})
        self.assertEqual(result["eligible"], [IP3, IP4, IP5])

    def test_15_details_lost_probe_packet_stays_pact(self):
        """Mat goi probe nhung metrics con moi -> van la PACT, co Score."""
        metrics = make_metrics(
            probe_ok={IP3: False, IP4: True, IP5: True},
            losses={IP3: 30, IP4: 0, IP5: 0},
            states={IP3: DEGRADED, IP4: HEALTHY, IP5: HEALTHY},
        )

        result = select_backend_with_details(
            metrics,
            {IP3: 0, IP4: 4, IP5: 8},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertEqual(result["method"], "PACT")
        self.assertNotEqual(result["selected"], IP3)
        self.assertEqual(set(result["scores"]), {IP3, IP4, IP5})

    def test_16_details_all_unhealthy(self):
        """Tất cả backend unhealthy thì không chọn server nào."""
        metrics = make_metrics(
            states={
                IP3: UNHEALTHY,
                IP4: UNHEALTHY,
                IP5: UNHEALTHY,
            }
        )

        result = select_backend_with_details(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )

        self.assertIsNone(result["selected"])
        self.assertEqual(result["method"], "None")
        self.assertEqual(result["scores"], {})
        self.assertEqual(result["eligible"], [])
        self.assertEqual(result["states"][IP3], UNHEALTHY)
        self.assertEqual(result["states"][IP4], UNHEALTHY)
        self.assertEqual(result["states"][IP5], UNHEALTHY)


    def test_17_smtp_false_excluded_from_pact(self):
        """Backend SMTP lỗi không được chọn bằng PACT."""
        metrics = make_metrics(
            smtp_ok={IP3: False, IP4: True, IP5: True}
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )
        self.assertIn(selected, (IP4, IP5))

    def test_18_smtp_none_excluded_from_pact(self):
        """Backend chưa xác nhận SMTP phải bị loại."""
        metrics = make_metrics(
            smtp_ok={IP3: None, IP4: True, IP5: True}
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )
        self.assertIn(selected, (IP4, IP5))

    def test_19_smtp_false_excluded_from_weighted_lc(self):
        """SMTP lỗi không được chọn cả khi fallback Weighted LC."""
        metrics = make_metrics(
            timestamps={IP3: 90, IP4: 90, IP5: 90},
            smtp_ok={IP3: False, IP4: True, IP5: True},
        )
        selected = select_backend(
            metrics,
            {IP3: 0, IP4: 4, IP5: 8},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )
        self.assertEqual(selected, IP4)

    def test_20_details_excludes_smtp_unavailable(self):
        """Details phải phản ánh đúng backend đủ điều kiện SMTP."""
        metrics = make_metrics(
            smtp_ok={IP3: False, IP4: True, IP5: None}
        )
        result = select_backend_with_details(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )
        self.assertEqual(result["selected"], IP4)
        self.assertEqual(result["eligible"], [IP4])

    def test_21_all_smtp_unavailable_returns_none(self):
        """Không có backend SMTP khả dụng thì trả về None."""
        metrics = make_metrics(
            smtp_ok={IP3: False, IP4: None, IP5: False}
        )
        result = select_backend_with_details(
            metrics,
            {IP3: 0, IP4: 0, IP5: 0},
            {IP3: 1, IP4: 1, IP5: 1},
            now=100,
        )
        self.assertIsNone(result["selected"])
        self.assertEqual(result["method"], "None")
        self.assertEqual(result["eligible"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
