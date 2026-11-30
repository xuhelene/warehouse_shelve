import pandas as pd
import pytest

from apps.warehouse_data import load_input


@pytest.mark.parametrize("location,slot", [
    ("01406-03-C-16-05-045", "C16-45-5"),
    ("01406-03-C-14-03-005", "C14-5-3"),
    ("01406-03-C-15-01-020", None),
    ("01406-03-C-16-06-045", None),
    ("01406-03-C-16-05-046", None),
])
def test_new_inventory_location_format(location, slot):
    frame = pd.read_csv("data/slotting/existing_inventory.csv", dtype=str).head(1)
    frame["货位编码"] = location
    result = load_input("inventory", frame.to_csv(index=False).encode(), "inventory.csv")
    assert result["rows"][0]["slot_id"] == slot
    assert result["rows"][0]["location_code"] == location
    assert bool(result["warnings"]) == (slot is None)
