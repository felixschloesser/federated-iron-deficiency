from typing import ClassVar

from django.db import migrations, models
from django.db.migrations.operations.base import Operation


class Migration(migrations.Migration):
    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("lab", "0008_sample_opted_out"),
    ]

    operations: ClassVar[list[Operation]] = [
        migrations.RemoveField(
            model_name="testrequest",
            name="clinical_indication",
        ),
        migrations.RemoveField(
            model_name="testrequest",
            name="collected_at",
        ),
        migrations.AddField(
            model_name="testrequest",
            name="screened",
            field=models.BooleanField(blank=True, null=True),
        ),
        # The default carries only rows of a development database through the
        # migration; the model keeps none.
        migrations.AddField(
            model_name="testrequest",
            name="sample_age_hours",
            field=models.PositiveSmallIntegerField(default=0),
            preserve_default=False,
        ),
    ]
