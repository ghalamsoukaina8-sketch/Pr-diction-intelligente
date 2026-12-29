import pandas as pd
import pytest

from estate.lineage import screen, snapshot


def test_screen_keeps_boundaries_and_preserves_source(tmp_path):
    frame = pd.DataFrame(
        {"price": [99999, 100000, 5000000, 5000001, 9999999], "surface": [100] * 5},
        index=[1, 3, 4, 8, 9],
    )
    clean, flagged = screen(frame, {})
    assert list(clean.index) == [3, 4]
    assert flagged.reason.tolist() == [
        "low_unit_price",
        "high_unit_price",
        "possible_placeholder",
    ]
    assert len(frame) == 5
    args = ({"training": clean}, flagged, "raw", {}, {}, tmp_path)
    manifest = snapshot(*args)
    assert snapshot(*args) == manifest
    assert (
        snapshot({"training": clean.iloc[:1]}, *args[1:])["version"]
        != manifest["version"]
    )
    path = tmp_path / "datasets" / manifest["version"] / "training.csv"
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="snapshot changed"):
        snapshot(*args)


def test_review_rejects_unmatched_records():
    from scripts.audit_prices import audit

    test = pd.DataFrame(
        [
            {
                "price": 9999999,
                "surface": 100,
                "city": "a",
                "bedrooms": 2,
                "bathrooms": 1,
                "district": "b",
                "age": "",
                "source_record": 12,
            }
        ]
    )
    review = test.drop(columns="source_record")
    assert audit(review, test).review.item() == "possible_placeholder"
    with pytest.raises(ValueError, match="outside"):
        audit(review.assign(price=1), test)
