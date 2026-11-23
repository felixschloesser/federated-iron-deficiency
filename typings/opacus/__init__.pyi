import torch
from torch import nn
from torch.optim import Optimizer
from torch.utils.data import DataLoader

class PrivacyEngine:
    def __init__(self, *, accountant: str = ..., secure_mode: bool = ...) -> None: ...
    def make_private[Batch](
        self,
        *,
        module: nn.Module,
        optimizer: Optimizer,
        data_loader: DataLoader[Batch],
        noise_multiplier: float,
        max_grad_norm: float,
        noise_generator: torch.Generator | None = ...,
        grad_sample_mode: str = ...,
    ) -> tuple[nn.Module, Optimizer, DataLoader[Batch]]: ...
    def get_epsilon(self, delta: float) -> float: ...
