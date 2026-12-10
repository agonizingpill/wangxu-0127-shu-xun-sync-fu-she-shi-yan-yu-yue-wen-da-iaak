"""排机时 · 窗口编排、翻倍不变性、撤权生效与签到幂等。"""
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from domain import beams, policies, proposals, schedule, teams
from runtime import dispatch
from runtime.errors import BusinessError
from runtime.storage import transaction
from tests.support import BusinessCase


def install(conn, beam, requests, *, policy="policy-s"):
    """Register one beam, one policy and one proposal per (team, hours) pair."""
    beams.apply(conn, {"ref": beam, "station": beam.upper(), "energy": 800}, "operator")
    policies.apply(conn, {"ref": policy, "beam_key": beam, "edition": 3, "active": True, "beams": beam}, "operator")
    refs = []
    seen = set()
    for index, (team, hours) in enumerate(requests):
        if team not in seen:
            seen.add(team)
            teams.apply(conn, {"ref": team, "team": f"组{team}", "policy_key": policy, "allowed": True, "policies": policy}, "operator")
        ref = f"{beam}-p{index}"
        proposals.apply(conn, {"ref": ref, "team_key": team, "beam_key": beam, "hours": hours, "teams": team, "beams": beam}, "operator")
        refs.append(ref)
    return refs


def by_proposal(result):
    return {entry["proposal"]: entry for entry in result["entries"]}


class ScheduleCase(BusinessCase):
    kind = "proposals"

    def setUp(self):
        super().setUp()
        self.beam = "beam-s"

    def build(self, requests, *, windows, window_hours):
        refs = install(self.conn, self.beam, requests)
        result = schedule.apply(self.conn, {"beam": self.beam, "windows": windows, "window_hours": window_hours}, "operator")
        return refs, by_proposal(result)


class PackingTests(ScheduleCase):
    def test_long_test_takes_whole_window_and_shorts_pair_across_teams(self):
        refs, entries = self.build(
            [("team-a", 6), ("team-b", 3), ("team-b", 3), ("team-c", 3)],
            windows=2, window_hours=6,
        )
        long_test, first, same_team, other_team = (entries[ref] for ref in refs)
        self.assertEqual((long_test["window"], long_test["slot"], long_test["slots"]), (0, 0, 2))
        self.assertEqual((first["window"], first["slot"]), (1, 0))
        # 同组的第二个短测不能与同组同窗，只能等空位。
        self.assertEqual(same_team["status"], "waitlisted")
        self.assertIsNone(same_team["window"])
        self.assertEqual((other_team["window"], other_team["slot"]), (1, 1))
        used = sum(entry["slots"] for entry in entries.values() if entry["status"] == "scheduled")
        self.assertEqual(used, 4)  # 能排满就排满：两窗四个半窗槽全部占满

    def test_recommendation_order_prefers_fuller_windows(self):
        refs, entries = self.build(
            [("team-a", 3), ("team-b", 6), ("team-c", 2)],
            windows=2, window_hours=6,
        )
        order = [entry["proposal"] for entry in sorted(entries.values(), key=lambda entry: entry["position"])]
        self.assertEqual(order, [refs[1], refs[0], refs[2]])
        self.assertEqual([entries[ref]["score"] for ref in refs], [50, 100, 33])

    def test_request_beyond_one_window_cannot_be_scheduled(self):
        refs, entries = self.build([("team-a", 8)], windows=2, window_hours=6)
        self.assertEqual(entries[refs[0]]["status"], "waitlisted")
        self.assertEqual((entries[refs[0]]["slots"], entries[refs[0]]["score"]), (0, 0))

    def test_reschedule_replaces_assignments_and_bumps_revision(self):
        self.build([("team-a", 6)], windows=1, window_hours=6)
        again = schedule.apply(self.conn, {"beam": self.beam, "windows": 2, "window_hours": 6}, "operator")
        self.assertEqual(again["revision"], 2)
        self.assertEqual(again["windows"], 2)
        self.assertEqual(len(again["entries"]), 1)

    def test_unknown_beam_is_rejected(self):
        with self.assertRaises(BusinessError) as failure:
            schedule.apply(self.conn, {"beam": "beam-missing", "windows": 1, "window_hours": 6}, "operator")
        self.assertEqual(failure.exception.code, "stale_reference")

    def test_inspect_missing_schedule_is_not_found(self):
        with self.assertRaises(BusinessError) as failure:
            schedule.inspect(self.conn, {"beam": "beam-missing"}, "viewer")
        self.assertEqual(failure.exception.status, 404)


class DoublingTests(ScheduleCase):
    """窗口和申请时数都翻倍：推荐次序和入选提案都该一样。"""

    kind = "proposals"

    def test_doubled_windows_and_hours_keep_order_and_selection(self):
        hours = [6, 4, 3, 2, 1]
        beam_a = "beam-double-a"
        beam_b = "beam-double-b"
        refs_a = install(self.conn, beam_a, [(f"team-a{i}", value) for i, value in enumerate(hours)])
        refs_b = install(self.conn, beam_b, [(f"team-b{i}", value * 2) for i, value in enumerate(hours)], policy="policy-s2")
        first = schedule.apply(self.conn, {"beam": beam_a, "windows": 3, "window_hours": 6}, "operator")
        second = schedule.apply(self.conn, {"beam": beam_b, "windows": 3, "window_hours": 12}, "operator")
        pairs = list(zip(
            sorted(first["entries"], key=lambda entry: entry["position"]),
            sorted(second["entries"], key=lambda entry: entry["position"]),
        ))
        self.assertEqual([entry["proposal"] for entry, _ in pairs], refs_a)
        self.assertEqual([entry["proposal"] for _, entry in pairs], refs_b)
        for before, after in pairs:
            self.assertEqual(before["score"], after["score"], "推荐分在翻倍后必须不变")
            self.assertEqual(before["status"], after["status"])
            self.assertEqual((before["window"], before["slot"], before["slots"]),
                             (after["window"], after["slot"], after["slots"]))
        selected_before = [entry["proposal"] for entry, _ in pairs if entry["status"] == "scheduled"]
        selected_after = [entry["proposal"] for _, entry in pairs if entry["status"] == "scheduled"]
        self.assertEqual(len(selected_before), len(selected_after))

    def test_score_tracks_ratio_not_absolute_hours(self):
        # 绝对时数评分会把 12 小时判成低分；按窗长比例评分在翻倍后依然最高。
        entries = install(self.conn, "beam-ratio", [("team-a", 12)])
        result = schedule.apply(self.conn, {"beam": "beam-ratio", "windows": 1, "window_hours": 12}, "operator")
        self.assertEqual(result["entries"][0]["score"], 100)
        self.assertEqual(result["entries"][0]["status"], "scheduled")


class RevocationTests(ScheduleCase):
    """晚到的撤权记录生效后：未签到退出，已签到仍占原时段，空位留空。"""

    kind = "proposals"

    def build_roster(self):
        refs, entries = self.build(
            [("team-a", 6), ("team-b", 3), ("team-b", 3), ("team-c", 3), ("team-a", 3)],
            windows=2, window_hours=6,
        )
        # p1 长测占 0 窗；p2(team-b) 与 p4(team-c) 分占 1 窗两半；p3、p5 候补。
        self.assertEqual([entries[ref]["status"] for ref in refs],
                         ["scheduled", "scheduled", "waitlisted", "scheduled", "waitlisted"])
        return refs

    def test_withdrawal_evicts_only_unchecked_proposals(self):
        refs = self.build_roster()
        long_p, leaver_p, leaver_wait_p, keeper_p, bystander_p = refs
        schedule.checkin(self.conn, {"proposal": keeper_p}, "operator")
        teams.withdraw(self.conn, {"ref": "team-b", "expected_revision": 1, "reason": "撤权"}, "admin")
        entries = by_proposal(schedule.inspect(self.conn, {"beam": self.beam}, "viewer"))
        self.assertEqual(entries[long_p]["status"], "scheduled")
        self.assertEqual(entries[leaver_p]["status"], "exited")
        self.assertEqual((entries[leaver_p]["window"], entries[leaver_p]["slot"]), (1, 0))
        self.assertEqual(entries[leaver_wait_p]["status"], "exited")
        keeper = entries[keeper_p]
        self.assertEqual((keeper["status"], keeper["window"], keeper["slot"], keeper["checked_in"]),
                         ("scheduled", 1, 1, 1))
        # 空位留空：撤出的半窗不回填给候补提案。
        self.assertEqual(entries[bystander_p]["status"], "waitlisted")
        self.assertIsNone(entries[bystander_p]["window"])
        occupied = {(entry["window"], entry["slot"]) for entry in entries.values() if entry["status"] == "scheduled"}
        self.assertEqual(occupied, {(0, 0), (1, 1)})

    def test_allowed_false_revision_also_revokes(self):
        refs = self.build_roster()
        teams.apply(self.conn, {
            "ref": "team-b", "team": "组team-b", "policy_key": "policy-s",
            "allowed": False, "policies": "policy-s", "expected_revision": 1,
        }, "operator")
        entries = by_proposal(schedule.inspect(self.conn, {"beam": self.beam}, "viewer"))
        self.assertEqual(entries[refs[1]]["status"], "exited")
        self.assertEqual(entries[refs[2]]["status"], "exited")
        self.assertEqual(entries[refs[0]]["status"], "scheduled")

    def test_checkin_retry_never_double_books_and_slots_stay_empty(self):
        refs = self.build_roster()
        keeper_p = refs[3]
        first = schedule.checkin(self.conn, {"proposal": keeper_p}, "operator")
        second = schedule.checkin(self.conn, {"proposal": keeper_p}, "operator")
        self.assertEqual(first, second)
        self.assertEqual((first["window"], first["slot"], first["checked_in"]), (1, 1, 1))
        teams.withdraw(self.conn, {"ref": "team-b", "expected_revision": 1, "reason": "撤权"}, "admin")
        # 最后一组撤权后重试签到：仍只占原时段，不重复占时。
        teams.withdraw(self.conn, {"ref": "team-c", "expected_revision": 1, "reason": "撤权"}, "admin")
        retry = schedule.checkin(self.conn, {"proposal": keeper_p}, "operator")
        self.assertEqual(retry, first)
        rows = self.conn.execute(
            "SELECT COUNT(*) AS n FROM schedule_assignments WHERE proposal=?", (keeper_p,),
        ).fetchone()
        self.assertEqual(rows["n"], 1)
        entries = by_proposal(schedule.inspect(self.conn, {"beam": self.beam}, "viewer"))
        self.assertEqual((entries[keeper_p]["status"], entries[keeper_p]["window"]), ("scheduled", 1))
        self.assertEqual(entries[refs[4]]["status"], "waitlisted")  # 空位依旧留空

    def test_checkin_after_revocation_is_refused(self):
        refs = self.build_roster()
        teams.withdraw(self.conn, {"ref": "team-b", "expected_revision": 1, "reason": "撤权"}, "admin")
        with self.assertRaises(BusinessError) as failure:
            schedule.checkin(self.conn, {"proposal": refs[1]}, "operator")
        self.assertEqual(failure.exception.code, "not_scheduled")

    def test_checkin_unknown_proposal_is_not_found(self):
        self.build_roster()
        with self.assertRaises(BusinessError) as failure:
            schedule.checkin(self.conn, {"proposal": "proposal-missing"}, "operator")
        self.assertEqual(failure.exception.status, 404)


class CommandRegistrationTests(unittest.TestCase):
    def test_roles(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "roles.sqlite3"
            with transaction(path) as conn:
                install(conn, "beam-r", [("team-a", 6)])
                schedule.apply(conn, {"beam": "beam-r", "windows": 1, "window_hours": 6}, "operator")
            with self.assertRaises(BusinessError) as failure:
                dispatch.invoke("schedule", {"beam": "beam-r", "windows": 1, "window_hours": 6}, "viewer", path)
            self.assertEqual(failure.exception.code, "forbidden")
            with self.assertRaises(BusinessError) as failure:
                dispatch.invoke("checkin", {"proposal": "beam-r-p0"}, "viewer", path)
            self.assertEqual(failure.exception.code, "forbidden")
            result = dispatch.invoke("inspect-schedule", {"beam": "beam-r"}, "viewer", path)
            self.assertEqual(result["beam"], "beam-r")
            for name in ("schedule", "inspect-schedule", "checkin"):
                self.assertIn(name, dispatch.list_for("operator"))


class PerformanceTests(unittest.TestCase):
    """单站 96 份申请：连查 100 次排班结果，至少 95 次在 5 毫秒内返回。"""

    def test_schedule_reads_stay_under_five_milliseconds(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "perf.sqlite3"
            with transaction(path) as conn:
                requests = [(f"team-p{i}", 6 if i % 3 == 0 else 3) for i in range(96)]
                install(conn, "beam-perf", requests)
                schedule.apply(conn, {"beam": "beam-perf", "windows": 64, "window_hours": 6}, "operator")
            dispatch.invoke("inspect-schedule", {"beam": "beam-perf"}, "viewer", path)  # 预热
            timings = []
            for _ in range(100):
                started = time.perf_counter()
                result = dispatch.invoke("inspect-schedule", {"beam": "beam-perf"}, "viewer", path)
                timings.append(time.perf_counter() - started)
            self.assertEqual(len(result["entries"]), 96)
            fast = sum(1 for elapsed in timings if elapsed < 0.005)
            self.assertGreaterEqual(fast, 95, f"only {fast}/100 reads under 5ms; slowest {max(timings)*1000:.1f}ms")


if __name__ == "__main__":
    unittest.main()
