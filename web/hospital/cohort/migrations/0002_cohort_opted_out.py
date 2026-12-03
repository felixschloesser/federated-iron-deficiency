from typing import ClassVar

from django.db import migrations, models
from django.db.migrations.operations.base import Operation


class Migration(migrations.Migration):
    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("cohort", "0001_initial"),
    ]

    operations: ClassVar[list[Operation]] = [
        # The default carries only rows of a development database through the
        # migration; the model keeps none.
        migrations.AddField(
            model_name="trainingcohort",
            name="opted_out",
            field=models.PositiveIntegerField(default=0),
            preserve_default=False,
        ),
    ]
