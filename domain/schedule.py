"""排机时 · 值班员按推荐分为实验提案排窗口。

窗口容量两个半窗槽：一窗做完一组长测，或两组各做一次短测。
推荐分只取决于申请时数与窗长的比值，窗口和时数同步翻倍时次序不变。
撤权生效后未签到的提案退出、已签到的仍占原时段；空位留空，不回填。
"""
from domain.contract import require_text, require_int
from domain import beams as beams_module
from domain import proposals as proposals_module
from domain import teams as teams_module
from runtime.errors import BusinessError

# Mirror the read_live chain (proposal -> team -> policy -> beam) in one join so
# the effective schedule stays a single indexed read even with 96 applications.
LIVE_PROPOSALS = """
    SELECT p.ref, p.team_key, p.hours, p.teams_ref, p.beams_ref
    FROM proposals_current AS p
    JOIN teams_current AS t
      ON t.ref = p.teams_ref AND t.revision = p.teams_revision
     AND t.withdrawn = 0 AND t.allowed = 1
    JOIN policies_current AS pol
      ON pol.ref = t.policies_ref AND pol.revision = t.policies_revision
     AND pol.withdrawn = 0
    JOIN beams_current AS pb
      ON pb.ref = pol.beams_ref AND pb.revision = pol.beams_revision
     AND pb.withdrawn = 0
    JOIN beams_current AS b
      ON b.ref = p.beams_ref AND b.revision = p.beams_revision
     AND b.withdrawn = 0
    WHERE p.withdrawn = 0
"""


def fit(hours, window_hours):
    """Half-window slots and recommendation score for one request.

    Pure ratio arithmetic: doubling both the window length and the requested
    hours yields the same slot count and the same score.
    """
    if hours > window_hours:
        return 0, 0
    slots = (2 * hours + window_hours - 1) // window_hours
    score = (100 * hours) // window_hours
    return slots, score


def pack(ranked, windows):
    """Place rank-ordered requests, filling the schedule as full as it goes.

    A long test (2 slots) needs a whole window; a short test (1 slot) prefers a
    half-open window held by another group over opening a fresh window. Two
    short tests share a window only when they belong to different groups.
    """
    empty = list(range(windows))
    half_open = []  # (window, free_slot, team) windows holding one short test
    for entry in ranked:
        entry["window"] = None
        entry["slot"] = None
        if entry["slots"] == 2:
            if empty:
                entry["window"] = empty.pop(0)
                entry["slot"] = 0
        elif entry["slots"] == 1:
            for index, (window, free_slot, team) in enumerate(half_open):
                if team != entry["team"]:
                    entry["window"] = window
                    entry["slot"] = free_slot
                    half_open.pop(index)
                    break
            if entry["window"] is None and empty:
                entry["window"] = empty.pop(0)
                entry["slot"] = 0
                half_open.append((entry["window"], 1, entry["team"]))
    return ranked


def rank(conn, beam, window_hours):
    """Eligible proposals for the beam in recommendation order."""
    rows = conn.execute(
        f"{LIVE_PROPOSALS} AND p.beams_ref = ?",
        (beam,),
    ).fetchall()
    ranked = []
    for row in rows:
        slots, score = fit(row["hours"], window_hours)
        ranked.append({
            "proposal": row["ref"],
            "team": row["teams_ref"],
            "slots": slots,
            "score": score,
        })
    ranked.sort(key=lambda entry: (-entry["score"], entry["proposal"]))
    return ranked


def present(run, rows):
    entries = []
    for row in rows:
        placed = row["window"] is not None
        if row["checked_in"]:
            status = "scheduled"
        elif not row["live"]:
            status = "exited"
        elif placed:
            status = "scheduled"
        else:
            status = "waitlisted"
        entries.append({
            "proposal": row["proposal"],
            "team": row["team"],
            "position": row["position"],
            "score": row["score"],
            "slots": row["slots"],
            "window": row["window"],
            "slot": row["slot"],
            "checked_in": row["checked_in"],
            "status": status,
        })
    return {
        "beam": run["beam"],
        "revision": run["revision"],
        "windows": run["windows"],
        "window_hours": run["window_hours"],
        "entries": entries,
    }


def apply(conn, body, role):
    beam = require_text(body, "beam", limit=80)
    windows = require_int(body, "windows", 1, 512)
    window_hours = require_int(body, "window_hours", 1, 512)
    source = require_text(body, "source", limit=80, default=role)
    if beams_module.read_live(conn, beam) is None:
        raise BusinessError("Unavailable beams reference", code="stale_reference")
    ranked = rank(conn, beam, window_hours)
    pack(ranked, windows)
    old = conn.execute("SELECT revision FROM schedule_runs WHERE beam=?", (beam,)).fetchone()
    revision = 1 if old is None else old["revision"] + 1
    conn.execute("DELETE FROM schedule_assignments WHERE beam=?", (beam,))
    conn.execute("DELETE FROM schedule_runs WHERE beam=?", (beam,))
    conn.execute(
        "INSERT INTO schedule_runs (beam, revision, windows, window_hours, source) VALUES (?, ?, ?, ?, ?)",
        (beam, revision, windows, window_hours, source),
    )
    for position, entry in enumerate(ranked):
        conn.execute(
            "INSERT INTO schedule_assignments (beam, proposal, team, position, score, slots, window, slot) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (beam, entry["proposal"], entry["team"], position, entry["score"], entry["slots"], entry["window"], entry["slot"]),
        )
    rows = [dict(entry, position=position, checked_in=0, live=1) for position, entry in enumerate(ranked)]
    return present({"beam": beam, "revision": revision, "windows": windows, "window_hours": window_hours}, rows)


def inspect(conn, body, role):
    beam = require_text(body, "beam", limit=80)
    run = conn.execute("SELECT * FROM schedule_runs WHERE beam=?", (beam,)).fetchone()
    if run is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    rows = conn.execute(
        f"""SELECT a.proposal, a.team, a.position, a.score, a.slots, a.window, a.slot, a.checked_in,
                   CASE WHEN live.ref IS NULL THEN 0 ELSE 1 END AS live
            FROM schedule_assignments AS a
            LEFT JOIN ({LIVE_PROPOSALS}) AS live ON live.ref = a.proposal
            WHERE a.beam = ?
            ORDER BY a.position""",
        (beam,),
    ).fetchall()
    return present(dict(run), [dict(row) for row in rows])


def checkin(conn, body, role):
    proposal = require_text(body, "proposal", limit=80)
    row = conn.execute(
        "SELECT * FROM schedule_assignments WHERE proposal=?",
        (proposal,),
    ).fetchone()
    if row is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    if not row["checked_in"]:
        placed = row["window"] is not None
        record = proposals_module.read_live(conn, proposal)
        grant = None if record is None else teams_module.read_live(conn, record["teams_ref"])
        if not placed or record is None or grant is None or not grant["allowed"]:
            raise BusinessError("Proposal holds no scheduled slot", code="not_scheduled")
        conn.execute(
            "UPDATE schedule_assignments SET checked_in=1 WHERE beam=? AND proposal=?",
            (row["beam"], proposal),
        )
    current = conn.execute(
        "SELECT * FROM schedule_assignments WHERE beam=? AND proposal=?",
        (row["beam"], proposal),
    ).fetchone()
    return {
        "proposal": proposal,
        "beam": current["beam"],
        "window": current["window"],
        "slot": current["slot"],
        "checked_in": current["checked_in"],
        "status": "checked_in",
    }
