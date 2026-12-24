from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('modules', '0004_module_state_in_sentence_case'),
    ]

    operations = [
        migrations.AddField(
            model_name='module',
            name='confirmed_files',
            field=models.CharField(blank=True, max_length=64),
        ),
    ]
