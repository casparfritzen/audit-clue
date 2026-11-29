"""Exercise the first-wave ordering for Stage A document requests."""

from evals.stage_a_request_plan import (
    REQUEST_BUDGETS,
    REQUEST_WINDOW,
    focused_request_order,
    paired_request_order,
    ranked_request_order,
    recommend_request_order,
)


def test_first_wave_prioritizes_focused_primaries_and_deduplicates_picks():
    """Wide leads still contribute their primary before the backup pass."""
    portfolio = [
        {
            "diagnostic_entry": "wide",
            "backup_entry": "wide backup",
            "metadata": {"entries": [f"entry {i}" for i in range(REQUEST_WINDOW + 1)]},
        },
        {"diagnostic_entry": "one", "backup_entry": "two"},
        {"diagnostic_entry": "two", "backup_entry": "three"},
    ]

    assert paired_request_order(portfolio) == ["wide", "wide backup", "one", "two", "three"]
    assert ranked_request_order(portfolio) == ["wide", "one", "two", "wide backup", "three"]
    assert recommend_request_order(portfolio) == ["one", "two", "wide", "three", "wide backup"]


def test_request_window_keeps_rank_order_for_equally_focused_leads():
    """Each cutoff is a prefix of one list of distinct requests."""
    portfolio = [
        {"diagnostic_entry": f"primary {i}", "backup_entry": f"backup {i}"}
        for i in range(REQUEST_WINDOW + 1)
    ]

    assert recommend_request_order(portfolio) == [f"primary {i}" for i in range(REQUEST_WINDOW)]
    assert paired_request_order(portfolio) == [
        f"{kind} {i}" for i in range(REQUEST_WINDOW // 2) for kind in ("primary", "backup")
    ]


def test_prioritizes_settled_backup_after_the_first_ten_picks():
    """Keep the focused prefix and use the existing backup invoice evidence."""
    portfolio = [
        {"diagnostic_entry": f"primary {i}", "backup_entry": f"backup {i}"}
        for i in range(REQUEST_WINDOW)
    ]
    portfolio[0]["metadata"] = {"backup_disbursement": "matching payment"}
    first_pass = REQUEST_BUDGETS[-2]
    focused = focused_request_order(portfolio)
    recommended = recommend_request_order(portfolio)
    assert recommended == [*focused[:first_pass], "backup 0", *focused[first_pass:-1]]
    assert "matching payment" not in recommended
