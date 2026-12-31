from django.core.validators import RegexValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("vault", "0002_name_inside_ciphertext")]
    operations = [
        migrations.AlterField(
            model_name="secret",
            name="name",
            field=models.CharField(
                max_length=150,
                unique=True,
                validators=[
                    RegexValidator(
                        "^[a-z][a-z0-9_.-]*$",
                        "Lower case letters, digits, dots, dashes and underscores.",
                    )
                ],
            ),
        ),
    ]
