from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ai_extract', '0014_merge_20261203_1642'),
    ]

    operations = [
        migrations.AddField(
            model_name='extractedentity',
            name='role',
            field=models.TextField(blank=True, default='', verbose_name='Role'),
        ),
    ]
