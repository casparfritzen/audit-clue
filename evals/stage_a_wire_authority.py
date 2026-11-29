"""Corroborate a recurring service-wire route from explicit delegation records."""

# Require an explicit service-fee purpose and USD cap on the delegation.
DOCUMENTED_SERVICE_WIRE_ENTRIES_SQL = """
WITH service_fee_wires AS (
    SELECT
        entry_number, posting_date, source,
        lowerUTF8(trim(extract(memo, '(?i)^wire payment - (.+?) service fee(?:[[:space:]]|$)'))) AS payee,
        sum(debit) AS amount,
        argMax((approver_id, approver), (debit, approver_id, approver)) AS approver
    FROM {db}.ledger
    WHERE dataset = {ds:String} AND source IN {gen_src:Array(String)} AND debit > 0
      AND payee IN {wire_payees:Array(String)}
    GROUP BY entry_number, posting_date, source, payee
), written_scopes AS (
    SELECT
        to_id, lowerUTF8(trim(to_name)) AS recipient_name, valid_from, valid_to,
        toDecimal64OrZero(replaceAll(extract(
            trim(scope),
            '(?i)^general service fee wires? up to (?:USD[[:space:]]+|[$])([0-9,]+(?:[.][0-9]{1,2})?)$'
        ), ',', ''), 2) AS cap
    FROM {db}.delegations
    WHERE dataset = {ds:String} AND valid_from IS NOT NULL AND valid_to IS NOT NULL
      AND cap > 0 AND (to_id != '' OR recipient_name != '')
), observed_routes AS (
    SELECT w.payee AS payee, w.source AS source, d.valid_from AS valid_from,
           d.valid_to AS valid_to, d.cap AS cap
    FROM service_fee_wires w
    INNER JOIN written_scopes d ON (
        (w.approver.1 != '' AND w.approver.1 = d.to_id)
        OR (w.approver.1 = '' AND lowerUTF8(trim(w.approver.2)) = d.recipient_name AND d.recipient_name != '')
    )
    WHERE w.posting_date BETWEEN d.valid_from AND d.valid_to AND w.amount <= d.cap
    GROUP BY w.payee, w.source, d.valid_from, d.valid_to, d.cap, d.to_id, d.recipient_name
    HAVING uniqExact(w.posting_date) >= 2
)
SELECT DISTINCT w.entry_number
FROM service_fee_wires w
INNER JOIN observed_routes r ON w.payee = r.payee AND w.source = r.source
WHERE w.posting_date BETWEEN r.valid_from AND r.valid_to AND w.amount <= r.cap
"""
