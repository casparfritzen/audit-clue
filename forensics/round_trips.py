"""Match manual cash outflows to same-amount customer billings and receipts."""

from typing import Any

from forensics.config import ROUND_TRIP_MIN_AMOUNT, ROUND_TRIP_WINDOW_DAYS


def find_round_trip_candidates(cur: Any) -> list[tuple]:
    """Evaluate quarter-end outflows and report candidate three-leg matches."""
    return cur.execute(
        """
        WITH entries AS (
            SELECT "Entry number" AS entry_no, "Posting date" AS dt, Source,
                   MIN("Preparer ID") AS prep_id, MIN("Approver ID") AS app_id,
                   ROUND(SUM(Credit) FILTER (WHERE account_is(Account, 'cash')), 2) AS cash_out,
                   ROUND(SUM(Debit) FILTER (WHERE account_is(Account, 'cash')), 2) AS cash_in,
                   ROUND(SUM(Debit) FILTER (WHERE account_is(Account, 'receivables')), 2) AS ar_debit,
                   ROUND(SUM(Credit) FILTER (WHERE account_is(Account, 'receivables')), 2) AS ar_credit,
                   COUNT(*) FILTER (WHERE account_is(Account, 'revenue') AND Credit > 0) AS sales_lines
            FROM ledger
            WHERE "Posting date" IS NOT NULL
              AND (journal_is(Source, 'general') OR journal_is(Source, 'bank')
                   OR journal_is(Source, 'treasury') OR journal_is(Source, 'sales')
                   OR journal_is(Source, 'customer_receipts'))
            GROUP BY 1, 2, 3
        ), outgoing AS (
            SELECT * FROM entries
            WHERE (journal_is(Source, 'general') OR journal_is(Source, 'bank') OR journal_is(Source, 'treasury'))
              AND prep_id IS NOT NULL AND TRIM(prep_id) <> ''
              AND cash_out >= ? AND COALESCE(cash_in, 0) = 0
              AND date_diff('day', dt, CAST(date_trunc('quarter', dt) + INTERVAL '3 months' - INTERVAL '1 day' AS DATE))
                  < ?
        ), paired AS (
            SELECT bill.entry_no AS invoice, bill.dt AS bill_dt, bill.ar_debit AS amount,
                   receipt.entry_no AS receipt, receipt.dt AS receipt_dt
            FROM entries bill
            JOIN entries receipt ON bill.ar_debit = receipt.ar_credit AND bill.ar_debit = receipt.cash_in
              AND date_diff('day', bill.dt, receipt.dt) BETWEEN 0 AND ?
            WHERE journal_is(bill.Source, 'sales') AND bill.sales_lines > 0 AND bill.ar_debit >= ?
              AND journal_is(receipt.Source, 'customer_receipts') AND receipt.entry_no <> bill.entry_no
        )
        SELECT out.entry_no, out.prep_id, out.app_id, out.cash_out, pair.invoice, pair.receipt
        FROM outgoing out
        LEFT JOIN paired pair ON pair.amount = out.cash_out
          AND pair.bill_dt >= out.dt AND date_diff('day', out.dt, pair.receipt_dt) BETWEEN 0 AND ?
        ORDER BY out.cash_out DESC, out.entry_no, pair.invoice, pair.receipt
        """,
        [ROUND_TRIP_MIN_AMOUNT, ROUND_TRIP_WINDOW_DAYS, ROUND_TRIP_WINDOW_DAYS,
         ROUND_TRIP_MIN_AMOUNT, ROUND_TRIP_WINDOW_DAYS],
    ).fetchall()
