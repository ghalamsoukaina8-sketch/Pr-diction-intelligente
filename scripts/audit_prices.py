"""Match prior error reviews to the exact test records of a dataset version."""

import argparse
from pathlib import Path

import pandas as pd

from estate.data import FEATURES


def audit(review, test):
    keys = ["price", *FEATURES]
    result = review.merge(test, on=keys, how="left", validate="1:1")
    if result.source_record.isna().any():
        raise ValueError("Review contains listings outside the test snapshot")
    result["review"] = "verify_large_or_premium"
    result.loc[result.price / result.surface > 50000, "review"] = "verify_unit_price"
    result.loc[result.price == 9999999, "review"] = "possible_placeholder"
    return result


def read(path):
    return pd.read_csv(
        path, keep_default_na=False, na_values={"bedrooms": [""], "bathrooms": [""]}
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("review", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    audit(read(args.review), read(args.snapshot / "test.csv")).to_csv(
        args.output, index=False
    )
