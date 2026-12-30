from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("tickets", "0012_ticket_parent_ticket_template_ticket_template_phase_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="processtemplatephase",
            name="phase_type",
            field=models.CharField(
                choices=[
                    ("requirements", "要件定義"),
                    ("basic_design", "基本設計"),
                    ("detail_design", "詳細設計"),
                    ("coding", "製造"),
                    ("unit_test", "単体テスト"),
                    ("integration_test", "結合テスト"),
                    ("acceptance_test", "受入テスト"),
                    ("release", "リリース"),
                ],
                max_length=20,
                verbose_name="工程",
            ),
        ),
        migrations.AlterField(
            model_name="ticket",
            name="status",
            field=models.CharField(
                choices=[
                    ("not_started", "未着手"),
                    ("in_progress", "対応中"),
                    ("pending_approval", "確認待ち"),
                    ("rejected", "差し戻し"),
                    ("completed", "完了"),
                    ("closed", "クローズ"),
                ],
                default="in_progress",
                max_length=20,
                verbose_name="チケット状態",
            ),
        ),
        migrations.CreateModel(
            name="ApprovalChain",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("open", "申請中"), ("rejected", "却下"), ("approved", "承認済み"), ("closed", "クローズ")], default="open", max_length=20, verbose_name="申請チェーン状態")),
                ("cycle", models.PositiveIntegerField(default=1, verbose_name="申請サイクル")),
                ("opened_at", models.DateTimeField(auto_now_add=True, verbose_name="開始日時")),
                ("closed_at", models.DateTimeField(blank=True, null=True, verbose_name="クローズ日時")),
                ("ticket", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="approval_chains", to="tickets.ticket", verbose_name="工程チケット")),
            ],
            options={"ordering": ["-opened_at", "-id"]},
        ),
        migrations.CreateModel(
            name="ApprovalApplication",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("submitted", "申請中"), ("approved", "承認済み"), ("rejected", "却下")], default="submitted", max_length=20, verbose_name="申請状態")),
                ("comment", models.TextField(blank=True, verbose_name="申請コメント")),
                ("submitted_at", models.DateTimeField(auto_now_add=True, verbose_name="申請日時")),
                ("review_comment", models.TextField(blank=True, verbose_name="却下・承認コメント")),
                ("reviewed_at", models.DateTimeField(blank=True, null=True, verbose_name="確認日時")),
                ("chain", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="applications", to="tickets.approvalchain", verbose_name="申請チェーン")),
                ("reviewed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="reviewed_approval_applications", to=settings.AUTH_USER_MODEL, verbose_name="確認者")),
                ("submitted_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="submitted_approval_applications", to=settings.AUTH_USER_MODEL, verbose_name="申請者")),
            ],
            options={"ordering": ["-submitted_at", "-id"]},
        ),
        migrations.CreateModel(
            name="ApplicationSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("document", "文書"), ("code", "ソースコード"), ("build", "ビルド成果物"), ("evidence", "エビデンス")], max_length=20, verbose_name="成果物種別")),
                ("reference", models.CharField(blank=True, max_length=500, verbose_name="成果物参照")),
                ("version_id", models.CharField(blank=True, max_length=200, verbose_name="文書バージョンID")),
                ("content_hash", models.CharField(blank=True, max_length=128, verbose_name="コンテンツハッシュ")),
                ("commit_sha", models.CharField(blank=True, max_length=40, verbose_name="コミットSHA")),
                ("artifact_id", models.CharField(blank=True, max_length=200, verbose_name="成果物ID")),
                ("pipeline_id", models.PositiveIntegerField(blank=True, null=True, verbose_name="CIジョブID")),
                ("parsed_metadata", models.JSONField(blank=True, default=dict, verbose_name="解析済みメタデータ")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="記録日時")),
                ("application", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="snapshots", to="tickets.approvalapplication", verbose_name="承認申請")),
                ("ticket", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="application_snapshots", to="tickets.ticket", verbose_name="工程チケット")),
            ],
            options={"ordering": ["kind", "id"]},
        ),
        migrations.CreateModel(
            name="AuditEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(choices=[("submitted", "承認申請"), ("approved", "承認"), ("rejected", "却下"), ("returned", "工程差し戻し"), ("phase_completed", "工程完了"), ("phase_started", "工程開始"), ("chain_closed", "申請チェーンクローズ")], max_length=30, verbose_name="操作")),
                ("comment", models.TextField(blank=True, verbose_name="コメント")),
                ("detail", models.JSONField(blank=True, default=dict, verbose_name="詳細")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="操作日時")),
                ("actor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="ticket_audit_events", to=settings.AUTH_USER_MODEL, verbose_name="操作者")),
                ("application", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="audit_events", to="tickets.approvalapplication", verbose_name="承認申請")),
                ("ticket", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="audit_events", to="tickets.ticket", verbose_name="チケット")),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="approvalchain",
            constraint=models.UniqueConstraint(fields=("ticket", "cycle"), name="uniq_approval_chain_ticket_cycle"),
        ),
    ]
