import os
import tempfile
import unittest
from unittest import mock

from test_config_sync import scada


class TrendHistorianBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.original_database = scada.TREND_HISTORY_DB
        self.original_last_retention = scada.TREND_HISTORY_LAST_RETENTION
        scada.TREND_HISTORY_DB = os.path.join(
            self.temporary.name, "TrendHistory.sqlite3",
        )
        scada.TREND_HISTORY_LAST_RETENTION = None

    def tearDown(self):
        scada.TREND_HISTORY_DB = self.original_database
        scada.TREND_HISTORY_LAST_RETENTION = self.original_last_retention
        self.temporary.cleanup()

    def _insert(self, device, records):
        connection = scada._trend_history_connect()
        try:
            connection.executemany(
                """
                INSERT INTO trend_samples (
                    captured_at, device, source_ip, quality,
                    voltage, current, active_power,
                    reactive_power, frequency
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        captured_at,
                        device,
                        "192.0.2.10",
                        quality,
                        value,
                        None if value is None else value + 0.1,
                        None if value is None else value + 0.2,
                        None if value is None else value + 0.3,
                        None if value is None else value + 0.4,
                    )
                    for captured_at, quality, value in records
                ],
            )
            connection.commit()
        finally:
            connection.close()

    def _snapshot(self, device, captured_at):
        return {
            "captured_at": captured_at,
            "device": device,
            "source_ip": "192.0.2.20",
            "quality": "ONLINE",
            "U": float(captured_at),
            "I": 2.0,
            "P": 3.0,
            "Q": 4.0,
            "f": 50.0,
        }

    def test_logger_persists_one_sample_per_device_per_second(self):
        scada.TREND_HISTORY_LAST_RETENTION = 100.0
        with mock.patch.object(
            scada, "_trend_device_snapshot", side_effect=self._snapshot,
        ), mock.patch.object(scada.time, "monotonic", return_value=101.0):
            scada._trend_history_log_once(1_000)
            scada._trend_history_log_once(1_000)
            scada._trend_history_log_once(1_001)

        connection = scada._trend_history_connect()
        try:
            counts = connection.execute(
                """
                SELECT captured_at, COUNT(*)
                FROM trend_samples
                GROUP BY captured_at
                ORDER BY captured_at
                """
            ).fetchall()
        finally:
            connection.close()
        expected_per_second = len(scada.TREND_DEVICES)
        self.assertEqual(
            counts,
            [(1_000, expected_per_second), (1_001, expected_per_second)],
        )

    def test_short_range_and_export_return_every_actual_record(self):
        device = "Test Device"
        records = [
            (captured_at, "ONLINE", float(captured_at) / 10.0)
            for captured_at in range(1_000, 1_060)
        ]
        self._insert(device, records)

        one_minute = scada._trend_history_query(
            device, 1_000, 1_059, max_points=720,
        )
        exported = scada._trend_history_query(
            device, 1_000, 1_059, max_points=0,
        )

        self.assertEqual(
            [row["captured_at"] for row in one_minute],
            list(range(1_000, 1_060)),
        )
        self.assertEqual(exported, one_minute)
        self.assertEqual(one_minute[17]["U"], 101.7)

    def test_reduction_is_bounded_and_keeps_actual_outage_row(self):
        device = "Test Device"
        records = [
            (
                captured_at,
                "OFFLINE" if captured_at == 104 else "ONLINE",
                None if captured_at == 104 else float(captured_at),
            )
            for captured_at in range(100, 109)
        ]
        self._insert(device, records)

        reduced = scada._trend_history_query(
            device, 100, 108, max_points=3,
        )

        self.assertLessEqual(len(reduced), 3)
        self.assertEqual(
            [row["captured_at"] for row in reduced], [100, 104, 108],
        )
        self.assertEqual(reduced[1]["quality"], "OFFLINE")
        self.assertIsNone(reduced[1]["U"])
        persisted = {
            captured_at: value for captured_at, _quality, value in records
        }
        for row in reduced:
            self.assertEqual(row["U"], persisted[row["captured_at"]])

    def test_nearest_is_bounded_inclusive_and_prefers_earlier_tie(self):
        device = "Test Device"
        self._insert(
            device,
            [
                (99, "ONLINE", 99.0),
                (100, "ONLINE", 100.0),
                (104, "OFFLINE", None),
                (106, "ONLINE", 106.0),
                (110, "NO DATA", None),
                (111, "ONLINE", 111.0),
            ],
        )

        bounded = scada._trend_history_query(
            device, 100, 110, max_points=0,
        )
        self.assertEqual(
            [row["captured_at"] for row in bounded],
            [100, 104, 106, 110],
        )
        tied = scada._trend_history_nearest(device, 105, 100, 110)
        self.assertEqual(tied["captured_at"], 104)
        self.assertEqual(tied["quality"], "OFFLINE")
        self.assertEqual(
            scada._trend_history_nearest(
                device, 105.5, 100, 110,
            )["captured_at"],
            106,
        )
        self.assertEqual(
            scada._trend_history_nearest(
                device, 110, 100, 110,
            )["quality"],
            "NO DATA",
        )
        self.assertIsNone(
            scada._trend_history_nearest(device, 99, 100, 110),
        )

    def test_retention_keeps_boundary_and_cleanup_is_throttled(self):
        device = "Test Device"
        retention_seconds = scada.TREND_HISTORY_RETENTION_DAYS * 86400
        epoch = retention_seconds + 1_000
        self._insert(
            device,
            [(999, "ONLINE", 999.0), (1_000, "ONLINE", 1_000.0)],
        )

        with mock.patch.object(
            scada, "_trend_device_snapshot", side_effect=self._snapshot,
        ), mock.patch.object(scada.time, "monotonic", return_value=10_000.0):
            scada._trend_history_log_once(epoch)

        retained = scada._trend_history_query(
            device, 0, epoch, max_points=0,
        )
        self.assertEqual(
            [row["captured_at"] for row in retained], [1_000],
        )

        self._insert(device, [(998, "ONLINE", 998.0)])
        with mock.patch.object(
            scada, "_trend_device_snapshot", side_effect=self._snapshot,
        ), mock.patch.object(scada.time, "monotonic", return_value=10_001.0):
            scada._trend_history_log_once(epoch + 1)

        before_next_cleanup = scada._trend_history_query(
            device, 0, epoch, max_points=0,
        )
        self.assertEqual(
            [row["captured_at"] for row in before_next_cleanup],
            [998, 1_000],
        )


if __name__ == "__main__":
    unittest.main()
