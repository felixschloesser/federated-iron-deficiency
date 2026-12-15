from typing import ClassVar

from django.db import migrations
from django.db.migrations.operations.base import Operation


class Migration(migrations.Migration):
    dependencies: ClassVar[list[tuple[str, str]]] = [
        ("practice", "0009_patient_opted_out_at_sample_opt_out_sent_at"),
    ]

    operations: ClassVar[list[Operation]] = [
        migrations.RenameField("order", "sent_at", "confirmed_at"),
        migrations.RenameField("sample", "opt_out_sent_at", "opt_out_confirmed_at"),
    ]
