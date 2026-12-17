from django.db import migrations, models
import django.db.models.deletion


def copy_membership(apps, schema_editor):
    load = apps.get_model("web", "Load")
    old = load._meta.get_field("groups").remote_field.through
    new = apps.get_model("web", "LoadGroup")
    alias = schema_editor.connection.alias
    rows = old.objects.using(alias).values_list("load_id", "studygroup_id")
    new.objects.using(alias).bulk_create(
        (new(load_id=load_id, group_id=group_id) for load_id, group_id in rows), batch_size=500,
    )
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def restore_membership(apps, schema_editor):
    load = apps.get_model("web", "Load")
    old = load._meta.get_field("groups").remote_field.through
    new = apps.get_model("web", "LoadGroup")
    alias = schema_editor.connection.alias
    rows = new.objects.using(alias).values_list("load_id", "group_id")
    old.objects.using(alias).bulk_create(
        (old(load_id=load_id, studygroup_id=group_id) for load_id, group_id in rows), batch_size=500,
    )
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    dependencies = [("web", "0002_remove_studygroup_group_period_order_and_more")]
    operations = [
        migrations.CreateModel(
            name="LoadGroup",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("load", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="web.load")),
                ("group", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="web.studygroup")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("load", "group"), name="unique_load_group")]},
        ),
        migrations.RunPython(copy_membership, restore_membership),
        migrations.RemoveField(model_name="load", name="groups"),
        migrations.AddField(model_name="load", name="groups", field=models.ManyToManyField(
            through="web.LoadGroup", to="web.studygroup", verbose_name="Учебные группы",
        )),
    ]
