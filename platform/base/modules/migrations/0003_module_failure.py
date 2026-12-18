from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('modules', '0002_module_delete_data'),
    ]

    operations = [
        migrations.AddField(
            model_name='module',
            name='failure',
            field=models.TextField(blank=True),
        ),
    ]
