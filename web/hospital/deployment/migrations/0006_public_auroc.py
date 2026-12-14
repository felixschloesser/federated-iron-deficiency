from typing import ClassVar

from django.db import migrations
from django.db.migrations.operations.base import Operation


class Migration(migrations.Migration):
    """The startup's AUROC comes from public data now, not from the hospitals."""

    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("deployment", "0005_target_sensitivity"),
    ]

    operations: ClassVar[list[Operation]] = [
        migrations.RenameField(
            model_name="deployedscreeningmodel",
            old_name="federated_auroc",
            new_name="public_auroc",
        ),
    ]
