from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0008_folder_tags'),
    ]

    operations = [
        migrations.AddField(
            model_name='folder',
            name='set_order',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
