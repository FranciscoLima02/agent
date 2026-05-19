"""
Lightweight local regression check for the bundled Kronos runtime.

This is adapted from the official upstream regression suite so we can validate
our embedded `backend/kronos_model` implementation without importing the full
Kronos repository into the app runtime.
"""

from __future__ import annotations

import argparse
import random
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from kronos_model import Kronos, KronosPredictor, KronosTokenizer

DATA_DIR = Path(__file__).resolve().parent / "tests" / "kronos_upstream" / "data"
FEATURE_NAMES = ["open", "high", "low", "close", "volume", "amount"]
SEED = 123


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.backends.cudnn.is_available():
        torch.backends.cudnn.deterministic = True
        torch.backends.cudnn.benchmark = False


def run_regression_check(
    model_id: str,
    tokenizer_id: str,
    model_revision: str,
    tokenizer_revision: str,
    context_len: int,
    device: str,
) -> None:
    set_seed(SEED)
    input_path = DATA_DIR / "regression_input.csv"
    expected_path = DATA_DIR / f"regression_output_{context_len}.csv"

    df = pd.read_csv(input_path, parse_dates=["timestamps"])
    expected_df = pd.read_csv(expected_path, parse_dates=["timestamps"])
    context_df = df.iloc[:context_len].copy()
    context_features = context_df[FEATURE_NAMES].reset_index(drop=True)
    x_timestamp = context_df["timestamps"].reset_index(drop=True)
    future_timestamp = df["timestamps"].iloc[context_len:context_len + len(expected_df)].reset_index(drop=True)
    expected = expected_df[FEATURE_NAMES].values.astype(np.float32)

    tokenizer = KronosTokenizer.from_pretrained(tokenizer_id, revision=tokenizer_revision)
    model = Kronos.from_pretrained(model_id, revision=model_revision)
    tokenizer.eval()
    model.eval()

    predictor = KronosPredictor(model, tokenizer, device=device, max_context=512)

    with torch.no_grad():
        pred_df = predictor.predict(
            df=context_features,
            x_timestamp=x_timestamp,
            y_timestamp=future_timestamp,
            pred_len=expected.shape[0],
            T=1.0,
            top_k=1,
            top_p=1.0,
            verbose=False,
            sample_count=1,
        )

    obtained = pred_df[FEATURE_NAMES].to_numpy(dtype=np.float32)
    abs_diff = np.abs(obtained - expected)
    rel_diff = abs_diff / (np.abs(expected) + 1e-9)

    print(f"context_len={context_len}")
    print(f"max_abs_diff={np.max(abs_diff):.8f}")
    print(f"max_rel_diff={np.max(rel_diff):.8f}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a local Kronos regression check.")
    parser.add_argument("--model-id", default="NeoQuasar/Kronos-small")
    parser.add_argument("--tokenizer-id", default="NeoQuasar/Kronos-Tokenizer-base")
    parser.add_argument("--model-revision", default="901c26c1332695a2a8f243eb2f37243a37bea320")
    parser.add_argument("--tokenizer-revision", default="0e0117387f39004a9016484a186a908917e22426")
    parser.add_argument("--context-len", type=int, choices=[256, 512], default=512)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()

    run_regression_check(
        model_id=args.model_id,
        tokenizer_id=args.tokenizer_id,
        model_revision=args.model_revision,
        tokenizer_revision=args.tokenizer_revision,
        context_len=args.context_len,
        device=args.device,
    )


if __name__ == "__main__":
    main()
