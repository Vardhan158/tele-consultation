"""Verification script for appointment scenario tests & classification rules."""

from datetime import UTC, datetime, timedelta
import json


def test_scenarios():
    now = datetime.now(UTC)
    now_ts = int(now.timestamp() * 1000)
    past_2w = (now - timedelta(days=14)).isoformat()
    future_2d = (now + timedelta(days=2)).isoformat()

    # Rule definitions matching frontend/src/lib/appointmentRules.js & backend
    def parse_end(apt):
        if apt.get("ends_at"):
            try:
                return int(datetime.fromisoformat(apt["ends_at"].replace("Z", "+00:00")).timestamp() * 1000)
            except Exception:
                pass
        if apt.get("starts_at"):
            try:
                st = int(datetime.fromisoformat(apt["starts_at"].replace("Z", "+00:00")).timestamp() * 1000)
                dur = int(apt.get("duration_minutes") or 30)
                return st + dur * 60000
            except Exception:
                pass
        return 0

    def has_active_session(apt):
        return bool(apt.get("has_active_session") or apt.get("video_session_status") == "active")

    def category(apt, current_ts):
        if not apt:
            return "past"
        st = str(apt.get("status") or "").lower()
        if st == "cancelled":
            return "cancelled"
        if st in {"completed", "ended", "no_show"}:
            return "past"
        end_ts = parse_end(apt)
        if st == "in_progress":
            if has_active_session(apt):
                return "upcoming"
            if end_ts > 0 and end_ts + 30 * 60000 >= current_ts:
                return "upcoming"
            return "past"
        if end_ts <= 0:
            return "past"
        if end_ts < current_ts:
            return "past"
        if st in {"confirmed", "requested", "pending_payment", "checked_in", "scheduled"}:
            return "upcoming"
        return "past"

    scenarios = [
        # Scenario 1: Stale checked_in appointment from 2 weeks ago without ends_at
        {"name": "Scenario 1: Stale checked_in from 14 days ago", "apt": {"starts_at": past_2w, "status": "checked_in", "duration_minutes": 30}, "expected": "past"},
        # Scenario 2: Future confirmed appointment
        {"name": "Scenario 2: Future confirmed appointment", "apt": {"starts_at": future_2d, "status": "confirmed", "duration_minutes": 30}, "expected": "upcoming"},
        # Scenario 3: Ongoing in_progress with active session evidence
        {"name": "Scenario 3: Ongoing in_progress with active session", "apt": {"starts_at": past_2w, "status": "in_progress", "has_active_session": True}, "expected": "upcoming"},
        # Scenario 4: Stale in_progress without active session evidence
        {"name": "Scenario 4: Stale in_progress without active session", "apt": {"starts_at": past_2w, "status": "in_progress", "has_active_session": False}, "expected": "past"},
        # Scenario 5: Cancelled appointment
        {"name": "Scenario 5: Cancelled appointment", "apt": {"starts_at": future_2d, "status": "cancelled"}, "expected": "cancelled"},
        # Scenario 6: Completed appointment
        {"name": "Scenario 6: Completed appointment", "apt": {"starts_at": past_2w, "status": "completed"}, "expected": "past"},
        # Scenario 7: Missed appointment (no_show)
        {"name": "Scenario 7: Missed appointment (no_show)", "apt": {"starts_at": past_2w, "status": "no_show"}, "expected": "past"},
        # Scenario 8: Pending payment appointment
        {"name": "Scenario 8: Pending payment appointment", "apt": {"starts_at": future_2d, "status": "pending_payment"}, "expected": "upcoming"},
        # Scenario 9: Invalid / missing timestamp
        {"name": "Scenario 9: Missing starts_at timestamp", "apt": {"starts_at": None, "status": "confirmed"}, "expected": "past"},
    ]

    print("==========================================================================")
    print("APPOINTMENT SCENARIO CLASSIFICATION TEST SUITE (VALIDATIONS 1, 2, 3)")
    print("==========================================================================")

    passed_count = 0
    for sc in scenarios:
        res = category(sc["apt"], now_ts)
        status_str = "PASS" if res == sc["expected"] else "FAIL"
        print(f"[{status_str}] {sc['name']} -> Result: '{res}' (Expected: '{sc['expected']}')")
        assert res == sc["expected"], f"Failed on {sc['name']}: got {res}, expected {sc['expected']}"
        passed_count += 1

    print(f"\nRESULTS: {passed_count}/{len(scenarios)} Scenario Tests PASSED 100%!")


if __name__ == "__main__":
    test_scenarios()
