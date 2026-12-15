"""Inference: a final model's probability of iron deficiency for one CBC. The
hospital decides what to do with it (web/hospital/deployment/models.py,
Screener)."""

from collections.abc import Mapping

import pandas as pd
import torch

from ml.shared.cohort import FEATURES
from ml.shared.final_model import Net
from ml.shared.validation import standardization


def probability(
    state_dict: dict[str, torch.Tensor],
    cbc: Mapping[str, float],
    age: int,
) -> float:
    """The probability of iron deficiency the weights give one CBC and age. Takes
    raw values and standardizes them with the fixed reference. Deciding who is
    screened is up to the caller."""
    values = pd.DataFrame([{**cbc, "RIDAGEYR": age}], columns=FEATURES)
    if values.isna().any(axis=None):
        raise ValueError("A CBC without all its values cannot be screened.")
    net = Net()
    net.load_state_dict(state_dict)
    net.eval()
    features = torch.tensor(values.values, dtype=torch.float32)
    mean, std = (
        torch.tensor(part[FEATURES].values, dtype=torch.float32)
        for part in standardization()
    )
    with torch.no_grad():
        return float(torch.sigmoid(net((features - mean) / std))[0])
