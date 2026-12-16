"""ml/shared/cohort.py must import without the training libraries: the practice's
image imports it (the demo's seeding reads the CBC variables from it) and holds
none of numpy, torch, scikit-learn, Opacus or Flower. Only the container tier
used to notice a heavy import there."""

import ast
from pathlib import Path

COHORT = Path(__file__).resolve().parents[2] / "ml" / "shared" / "cohort.py"
# What the practice's image does not have.
HEAVY = {"numpy", "torch", "sklearn", "opacus", "flwr"}


def runtime_imports(source: str) -> set[str]:
    """The top-level packages the module imports when it runs: not those only
    imported under `if TYPE_CHECKING`."""
    tree = ast.parse(source)
    guarded = {
        child
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "TYPE_CHECKING"
        for child in ast.walk(node)
    }
    found: set[str] = set()
    for node in ast.walk(tree):
        if node in guarded:
            continue
        if isinstance(node, ast.Import):
            found |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


def test_the_cohort_module_imports_none_of_the_training_libraries() -> None:
    assert runtime_imports(COHORT.read_text()) & HEAVY == set()


def test_the_check_sees_a_heavy_import_and_ignores_a_type_checking_one() -> None:
    source = (
        "import hashlib\nfrom typing import TYPE_CHECKING\nimport numpy as np\n"
        "if TYPE_CHECKING:\n    import torch\n"
    )
    assert runtime_imports(source) == {"hashlib", "typing", "numpy"}
