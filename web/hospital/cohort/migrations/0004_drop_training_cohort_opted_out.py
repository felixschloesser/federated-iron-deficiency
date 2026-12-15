from typing import ClassVar

from django.db import migrations
from django.db.migrations.operations.base import Operation


class Migration(migrations.Migration):
    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("cohort", "0003_training_cohort_lab_records"),
    ]

    operations: ClassVar[list[Operation]] = [
        migrations.RemoveField(
            model_name="trainingcohort",
            name="opted_out",
        ),
    ]
