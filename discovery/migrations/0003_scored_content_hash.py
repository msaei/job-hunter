import hashlib
import json

from django.db import migrations, models


def rehash(apps, schema_editor):
    """Hash only scored fields, keeping current assessments current and stale ones stale."""
    Posting = apps.get_model('discovery', 'Posting')
    Assessment = apps.get_model('discovery', 'Assessment')
    for posting in Posting.objects.only('role', 'description', 'content_hash').iterator():
        # Copied from discovery.utils so later changes there cannot alter this migration.
        data = {'role': posting.role, 'description': posting.description}
        new = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        Assessment.objects.filter(posting_id=posting.pk, content_hash=posting.content_hash).update(content_hash=new)
        # update() leaves retrieved_at (auto_now) untouched.
        Posting.objects.filter(pk=posting.pk).update(content_hash=new)


class Migration(migrations.Migration):

    dependencies = [
        ('discovery', '0002_manual_scoring'),
    ]

    operations = [
        migrations.AlterField(
            model_name='run',
            name='state',
            field=models.CharField(choices=[('queued', 'Queued'), ('running', 'Running'), ('complete', 'Complete'), ('failed', 'Failed'), ('cancelled', 'Cancelled')], default='queued', max_length=20),
        ),
        migrations.RunPython(rehash, migrations.RunPython.noop),
    ]
