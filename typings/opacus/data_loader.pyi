import torch
from torch.utils.data import DataLoader

class DPDataLoader[Batch](DataLoader[Batch]):
    @classmethod
    def from_data_loader(
        cls, data_loader: DataLoader[Batch], *, generator: torch.Generator | None = ...
    ) -> DPDataLoader[Batch]: ...
