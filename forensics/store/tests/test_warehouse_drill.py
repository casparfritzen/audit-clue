"""Exercise the warehouse readback with colliding entry numbers and modified content."""

import csv
import gzip
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from forensics.store.warehouse_drill import verify_case_drill


def test_drill_rejects_same_count_from_another_case(tmp_path):
    """Check the partition parameter, identity and amounts independently of row count."""
    fields = ["Entry number","Line","Line ID","Posting date","Source","Document number","Memo",
              "Account","Debit","Credit","Preparer ID","Approver ID","Company","Company code"]
    with gzip.open(tmp_path / "ledger.csv.gz", "wt") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerow(["TX-A",1,"line-a","2031-07-21","Journal A","doc","note","ledger",8,0,"staff","boss","Demo","D"])
    row = ["partition","Demo","D","TX-A",1,"line-a",date(2031,7,21),"Journal A","doc","note","ledger",
           Decimal(8),Decimal(0),"staff","boss"]

    def query(sql, parameters):
        """Return an independently prepared warehouse row."""
        assert parameters == {"ds": "partition", "eno": "TX-A"}
        assert "dataset = {ds:String}" in sql
        return SimpleNamespace(result_rows=[row])

    client = SimpleNamespace(query=query)
    assert verify_case_drill(client, "audit", "partition", tmp_path) == {"drill_entry":"TX-A","drill_lines":1}
    for index, changed in ((1, "Other Company"), (6, date(2031,7,20)), (11, Decimal(9))):
        original = row[index]
        row[index] = changed
        with pytest.raises(ValueError, match="differs"):
            verify_case_drill(client, "audit", "partition", tmp_path)
        row[index] = original
