"""Match similar AP invoices to separate cash disbursements."""

ALTERED_DUPLICATE_PAYMENTS_SQL = """
WITH '(?i)^(.+?)[[:space:]]+inv[[:space:]]+([^[:space:]]+)' AS invoice_memo,
ap AS (
    SELECT
        entry_number, posting_date, document_number, preparer,
        trim(extract(memo, invoice_memo)) AS sup,
        sum(credit) AS amt
    FROM {db}.ledger
    WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0
      AND sup != '' AND document_number != '' AND NOT startsWith(upper(document_number), 'CR-')
    GROUP BY entry_number, posting_date, document_number, preparer, sup
), disbursements AS (
    WITH extractGroups(replaceRegexpOne(
        trim(memo),
        '(?i)^(?:(?:ap|supplier|vendor)[[:space:]]+)?(?:pymt|payment)[[:space:]]*-[[:space:]]*',
        ''
    ), invoice_memo) AS invoice_parts
    SELECT
        entry_number, posting_date,
        lowerUTF8(trim(invoice_parts[1])) AS supplier_key,
        upper(invoice_parts[2]) AS ref,
        sum(debit) AS amt
    FROM {db}.ledger
    WHERE dataset = {ds:String} AND source IN {cd_src:Array(String)} AND debit > 0
      AND supplier_key != '' AND ref != ''
    GROUP BY entry_number, posting_date, supplier_key, ref
), paid_invoices AS (
    SELECT
        i.entry_number AS entry_number, i.posting_date AS posting_date,
        i.document_number AS document_number, i.preparer AS preparer, i.sup AS sup, i.amt AS amt,
        groupUniqArray(2)(p.entry_number) AS payments
    FROM ap i
    INNER JOIN disbursements p
      ON lowerUTF8(i.sup) = p.supplier_key AND upper(i.document_number) = p.ref
     AND i.amt = p.amt AND p.posting_date >= i.posting_date
    GROUP BY i.entry_number, i.posting_date, i.document_number, i.preparer, i.sup, i.amt
), refunds AS (
    SELECT
        round(credit, 2) AS amt,
        groupUniqArray((posting_date, lowerUTF8(memo), upperUTF8(
            extract(memo, '(?i)(?:^|[[:space:]])inv[[:space:]]+([^[:space:]]+)')
        ))) AS refund_records
    FROM {db}.ledger
    WHERE dataset = {ds:String} AND source IN {cr_src:Array(String)}
      AND positionCaseInsensitive(memo, 'refund') > 0 AND credit > 0
    GROUP BY amt
), pairs_raw AS (
    SELECT
        a.sup AS sup,
        b.preparer AS prep,
        b.entry_number AS e2,
        a.document_number AS d1,
        b.document_number AS d2,
        b.amt AS amt,
        b.posting_date AS duplicate_date,
        (
            positionCaseInsensitive(b.document_number, a.document_number) > 0
            OR positionCaseInsensitive(a.document_number, b.document_number) > 0
            OR levenshteinDistance(a.document_number, b.document_number) <= 2
        ) AS is_altered_ref
    FROM paid_invoices a
    INNER JOIN paid_invoices b
      ON lowerUTF8(a.sup) = lowerUTF8(b.sup)
     AND a.amt = b.amt
     AND (a.posting_date, a.entry_number) < (b.posting_date, b.entry_number)
     AND dateDiff('day', a.posting_date, b.posting_date) <= 30
    WHERE a.entry_number != b.entry_number
      AND a.amt >= 500 AND upper(a.document_number) != upper(b.document_number)
      -- Two IDs per invoice are enough to tell whether distinct disbursements exist.
      AND (a.payments[1] != b.payments[1] OR length(a.payments) > 1 OR length(b.payments) > 1)
), pairs AS (
    SELECT
        p.*,
        arrayExists(refund ->
            refund.1 >= p.duplicate_date AND position(refund.2, lowerUTF8(p.sup)) > 0
            AND refund.3 = upperUTF8(p.d2), r.refund_records
        ) AS refund_hits
    FROM pairs_raw p
    LEFT JOIN refunds r ON r.amt = p.amt
)
SELECT
    sup, prep,
    count() AS total_pairs,
    countIf(is_altered_ref) AS altered_pairs,
    countIf(refund_hits) AS refunded_pairs,
    sumIf(amt, is_altered_ref AND NOT refund_hits) AS net_dup_amt,
    groupUniqArrayIf((amt, e2, d1, d2), is_altered_ref AND NOT refund_hits) AS qualifying_pairs,
    sum(length(qualifying_pairs)) OVER (PARTITION BY lowerUTF8(sup)) >= 2
        OR sum(net_dup_amt) OVER (PARTITION BY lowerUTF8(sup)) >= 1000 AS qualifies_supplier
FROM pairs
GROUP BY sup, prep
ORDER BY altered_pairs DESC, net_dup_amt DESC, sup, prep
"""
