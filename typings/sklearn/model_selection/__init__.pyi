from collections.abc import Iterator

import numpy as np
from numpy.typing import ArrayLike, NDArray

def train_test_split[T](
    array: T,
    /,
    *,
    test_size: float,
    stratify: ArrayLike | None = None,
    random_state: int | None = None,
) -> list[T]: ...

class StratifiedKFold:
    def __init__(
        self,
        n_splits: int = ...,
        *,
        shuffle: bool = ...,
        random_state: int | None = ...,
    ) -> None: ...
    def split(
        self, X: ArrayLike, y: ArrayLike
    ) -> Iterator[tuple[NDArray[np.intp], NDArray[np.intp]]]: ...
