from django.db import migrations, models


def copy_set_tags_to_folders(apps, schema_editor):
    Folder = apps.get_model('core', 'Folder')
    for folder in Folder.objects.all():
        tag_ids = {
            tag_id for tag_id in folder.sets.values_list('tags__id', flat=True) if tag_id
        }
        if tag_ids:
            folder.tags.add(*tag_ids)


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0007_translationcache'),
    ]

    operations = [
        migrations.AddField(
            model_name='folder',
            name='tags',
            field=models.ManyToManyField(
                blank=True, related_name='folders', to='core.tag'
            ),
        ),
        migrations.RunPython(copy_set_tags_to_folders, noop),
    ]
