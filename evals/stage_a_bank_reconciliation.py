"""Find posted supplier wires whose invoice cannot be tied out in Stage A."""

DIRECT_SUPPLIER_WIRE_RECONCILIATION_SQL = """
WITH bank_wires AS (
    SELECT
        entry_number AS wire_entry,
        posting_date AS wire_date,
        lowerUTF8(trim(extract(
            anyIf(memo, positionCaseInsensitive(memo, 'wire payment -') > 0),
            '(?i)^wire payment - (.+?) (?:settlement|service fee|monthly retainer)(?:[[:space:]]|$)'
        ))) AS supplier_key,
        sum(debit) AS wire_amount,
        sumIf(credit, account IN {cash_acc:Array(String)}) AS cash_credit,
        argMaxIf(account, (debit, account), debit > 0) AS expense_account,
        countIf(debit > 0 AND account IN {payables_acc:Array(String)}) AS has_payables
    FROM {db}.ledger
    WHERE dataset = {ds:String} AND source IN {bank_src:Array(String)}
    GROUP BY wire_entry, wire_date
    HAVING supplier_key != '' AND wire_amount > 0 AND cash_credit = wire_amount AND has_payables = 0
), ap_invoices AS (
    SELECT
        entry_number AS invoice_entry,
        posting_date AS invoice_date,
        lowerUTF8(trim(extract(memo, '(?i)^(.+?) inv '))) AS supplier_key,
        sum(credit) AS invoice_amount
    FROM {db}.ledger
    WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)}
      AND account IN {payables_acc:Array(String)} AND credit > 0
    GROUP BY invoice_entry, invoice_date, supplier_key
    HAVING supplier_key != ''
), registered_ap_vendors AS (
    SELECT supplier_key
    FROM ap_invoices
    WHERE supplier_key IN (SELECT lowerUTF8(trim(name)) FROM {db}.suppliers WHERE dataset = {ds:String})
    GROUP BY supplier_key
    HAVING uniqExact(invoice_entry) >= 2
), invoice_wire_pairs AS (
    SELECT w.wire_entry AS wire_entry,
           count() OVER (PARTITION BY w.wire_entry) AS possible_invoice_count,
           count() OVER (PARTITION BY a.invoice_entry) AS possible_wire_count
    FROM bank_wires w
    INNER JOIN ap_invoices a ON w.supplier_key = a.supplier_key AND w.wire_amount = a.invoice_amount
    WHERE dateDiff('day', a.invoice_date, w.wire_date) BETWEEN 0 AND 90
)
SELECT
    expense_account, sum(wire_amount) AS exposure,
    arrayReverseSort(groupUniqArray((wire_amount, wire_entry))) AS wires
FROM bank_wires
WHERE supplier_key IN (SELECT supplier_key FROM registered_ap_vendors)
  AND wire_entry NOT IN (
      SELECT wire_entry FROM invoice_wire_pairs
      WHERE possible_invoice_count = 1 AND possible_wire_count = 1
  )
GROUP BY expense_account
HAVING uniqExact(wire_date) >= 2
ORDER BY exposure DESC, expense_account
LIMIT 3
"""
