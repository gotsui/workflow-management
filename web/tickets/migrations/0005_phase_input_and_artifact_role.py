from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("tickets", "0004_alter_updatehistory_application_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="stageartifact",
            name="artifact_role",
            field=models.CharField(
                choices=[("input", "Input"), ("output", "Output")],
                default="output",
                max_length=10,
                verbose_name="成果物区分",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="stageartifact",
            name="uniq_stage_artifact_output",
        ),
        migrations.AddConstraint(
            model_name="stageartifact",
            constraint=models.UniqueConstraint(
                fields=("stage", "artifact_role", "output_type"),
                name="uniq_stage_artifact_role_output",
            ),
        ),
        migrations.CreateModel(
            name="ProcessTemplatePhaseInput",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "input_type",
                    models.CharField(
                        choices=[
                            ("document_requirements", "要件定義書"),
                            ("document_basic_design", "基本設計書"),
                            ("document_detail_design", "詳細設計書"),
                            ("source_code", "ソースコード"),
                            ("build_artifact", "ビルド成果物"),
                            ("mr_develop_to_main", "MR（develop → main）"),
                            ("test_report", "テスト結果報告書"),
                            ("evidence", "エビデンス"),
                            ("upstream_mr", "本流リポジトリMR"),
                        ],
                        max_length=50,
                        verbose_name="成果物種別",
                    ),
                ),
                ("is_required", models.BooleanField(default=False, verbose_name="必須")),
                ("display_name", models.CharField(max_length=100, verbose_name="表示名")),
                (
                    "template_phase",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="input_definitions",
                        to="tickets.processtemplatephase",
                        verbose_name="テンプレート工程",
                    ),
                ),
            ],
            options={
                "verbose_name": "工程Input",
                "verbose_name_plural": "工程Input",
                "ordering": ["template_phase", "id"],
            },
        ),
        migrations.AddConstraint(
            model_name="processtemplatephaseinput",
            constraint=models.UniqueConstraint(
                fields=("template_phase", "input_type"),
                name="uniq_template_phase_input_type",
            ),
        ),
    ]
