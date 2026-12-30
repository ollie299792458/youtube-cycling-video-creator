import unittest
from datetime import datetime, timezone

from cycling_video_creator.scheduler import find_next_available_slot, format_utc_rfc3339


class TestScheduler(unittest.TestCase):
    def test_daily_schedule_after_seeded_today(self):
        # Today 2026-12-02 18:00Z is seeded; current time is 2026-12-02 19:50Z
        now = datetime(2026, 12, 2, 19, 50, tzinfo=timezone.utc)
        slot = find_next_available_slot(
            timezone_name="Europe/London",
            schedule_days=["daily"],
            publish_time="18:00",
            min_lead_hours=2.0,
            occupied_slots=["2026-12-02T18:00:00Z"],
            now=now,
        )
        self.assertEqual(format_utc_rfc3339(slot), "2026-12-03T18:00:00Z")

    def test_min_lead_hours_skips_today_if_too_soon(self):
        # Current time is 17:00Z, publish_time is 18:00, min_lead_hours is 2.0 -> must skip today
        now = datetime(2026, 12, 2, 17, 0, tzinfo=timezone.utc)
        slot = find_next_available_slot(
            timezone_name="Europe/London",
            schedule_days=["daily"],
            publish_time="18:00",
            min_lead_hours=2.0,
            occupied_slots=[],
            now=now,
        )
        self.assertEqual(format_utc_rfc3339(slot), "2026-12-03T18:00:00Z")

    def test_weekday_subset_and_start_date(self):
        # 2026-12-02 is Wednesday; mon/fri only -> next is Friday 2026-12-04
        now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        slot = find_next_available_slot(
            timezone_name="Europe/London",
            schedule_days=["mon", "fri"],
            publish_time="18:00",
            min_lead_hours=2.0,
            occupied_slots=[],
            start_date="2026-12-05",  # Saturday -> next mon/fri is Mon 2026-12-07
            now=now,
        )
        self.assertEqual(format_utc_rfc3339(slot), "2026-12-07T18:00:00Z")

    def test_bst_daylight_saving_conversion(self):
        # In July, Europe/London is BST (UTC+1), so 18:00 local == 17:00Z
        now = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
        slot = find_next_available_slot(
            timezone_name="Europe/London",
            schedule_days=["daily"],
            publish_time="18:00",
            min_lead_hours=2.0,
            occupied_slots=[],
            now=now,
        )
        self.assertEqual(format_utc_rfc3339(slot), "2026-07-01T17:00:00Z")

    def test_every_other_day_interval(self):
        now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        slot1 = find_next_available_slot(
            timezone_name="Europe/London",
            schedule_days=["daily"],
            publish_time="18:00",
            min_lead_hours=2.0,
            occupied_slots=["2026-12-08T18:00:00Z"],
            now=now,
            interval_days=2,
        )
        self.assertEqual(format_utc_rfc3339(slot1), "2026-12-10T18:00:00Z")

        slot2 = find_next_available_slot(
            timezone_name="Europe/London",
            schedule_days=["daily"],
            publish_time="18:00",
            min_lead_hours=2.0,
            occupied_slots=["2026-12-08T18:00:00Z", "2026-12-10T18:00:00Z"],
            now=now,
            interval_days=2,
        )
        self.assertEqual(format_utc_rfc3339(slot2), "2026-12-12T18:00:00Z")


if __name__ == "__main__":
    unittest.main()
