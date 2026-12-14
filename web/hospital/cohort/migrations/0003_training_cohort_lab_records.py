from typing import ClassVar

from django.db import migrations, models
from django.db.migrations.operations.base import Operation


class Migration(migrations.Migration):
    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("cohort", "0002_cohort_opted_out"),
    ]

    operations: ClassVar[list[Operation]] = [
        migrations.AddField(
            model_name="trainingcohort",
            name="lab_records",
            field=models.ManyToManyField(related_name="+", to="cohort.labrecord"),
        ),
    ]
