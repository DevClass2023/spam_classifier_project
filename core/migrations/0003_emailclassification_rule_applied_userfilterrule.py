import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0002_alter_emailclassification_user'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='emailclassification',
            name='rule_applied',
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name='emailclassification',
            name='email_text',
            field=models.TextField(validators=[django.core.validators.MaxLengthValidator(50000)]),
        ),
        migrations.CreateModel(
            name='UserFilterRule',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('rule_type', models.CharField(choices=[('blacklist', 'Blacklist'), ('whitelist', 'Whitelist')], max_length=10)),
                ('rule_category', models.CharField(choices=[('sender', 'Sender Email'), ('domain', 'Sender Domain'), ('keyword', 'Keyword in Body')], max_length=10)),
                ('value', models.CharField(help_text='Email address, domain, or keyword to match', max_length=255)),
                ('is_active', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='filter_rules', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ['rule_type', 'rule_category', 'value'],
                'unique_together': {('user', 'rule_type', 'rule_category', 'value')},
            },
        ),
    ]
