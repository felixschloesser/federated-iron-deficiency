from typing import ClassVar

from django.db import migrations, models
from django.db.migrations.operations.base import Operation
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("lab", "0010_sample_opted_out_no_time"),
    ]

    operations: ClassVar[list[Operation]] = [
        # The default carries only rows of a development database through the
        # migration; the model keeps none.
        migrations.AddField(
            model_name="testrequest",
            name="arrived_at",
            field=models.DateTimeField(default=timezone.now),
            preserve_default=False,
        ),
    ]
