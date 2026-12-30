import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def migrate_approval_records(apps, schema_editor):
    ApprovalChain = apps.get_model("tickets", "ApprovalChain")
    ApprovalApplication = apps.get_model("tickets", "ApprovalApplication")
    ApplicationSnapshot = apps.get_model("tickets", "ApplicationSnapshot")
    ApprovalHistory = apps.get_model("tickets", "ApprovalHistory")

    for chain in ApprovalChain.objects.all().iterator():
        stage_id = chain.stage_id or chain.ticket_id
        applications = ApprovalApplication.objects.filter(chain_id=chain.id)
        for application in applications.iterator():
            snapshots = [
                {
                    "kind": snapshot.kind,
                    "output_type": snapshot.output_type,
                    "reference": snapshot.reference,
                    "version_id": snapshot.version_id,
                    "content_hash": snapshot.content_hash,
                    "commit_sha": snapshot.commit_sha,
                    "artifact_id": snapshot.artifact_id,
                    "artifact_uri": snapshot.artifact_uri,
                    "artifact_hash": snapshot.artifact_hash,
                    "pipeline_id": snapshot.pipeline_id,
                    "mr_iid": snapshot.mr_iid,
                    "mr_url": snapshot.mr_url,
                    "parsed_metadata": snapshot.parsed_metadata,
                    "created_at": snapshot.created_at.isoformat(),
                }
                for snapshot in ApplicationSnapshot.objects.filter(
                    application_id=application.id
                )
            ]
            ApprovalApplication.objects.filter(pk=application.pk).update(
                stage_id=stage_id,
                chain_cycle=chain.cycle,
                chain_status="open" if chain.status == "open" else "closed",
                chain_closed_at=chain.closed_at,
                chain_closed_reason=chain.closed_reason,
                snapshots=snapshots,
            )
            if application.status in ("approved", "rejected"):
                history = ApprovalHistory.objects.create(
                    application_id=application.id,
                    decision=application.status,
                    actor_id=application.reviewed_by_id,
                    comment=application.review_comment,
                )
                ApprovalHistory.objects.filter(pk=history.pk).update(
                    decided_at=application.reviewed_at or application.submitted_at
                )


def restore_approval_records(apps, schema_editor):
    ApprovalChain = apps.get_model("tickets", "ApprovalChain")
    ApprovalApplication = apps.get_model("tickets", "ApprovalApplication")
    ApplicationSnapshot = apps.get_model("tickets", "ApplicationSnapshot")
    ApprovalHistory = apps.get_model("tickets", "ApprovalHistory")

    for application in ApprovalApplication.objects.select_related("stage").iterator():
        chain, created = ApprovalChain.objects.get_or_create(
            ticket_id=application.stage_id,
            cycle=application.chain_cycle,
            defaults={
                "stage_id": application.stage_id,
                "status": application.chain_status,
                "closed_at": application.chain_closed_at,
                "closed_reason": application.chain_closed_reason,
            },
        )
        if created:
            first_application = (
                ApprovalApplication.objects.filter(
                    stage_id=application.stage_id,
                    chain_cycle=application.chain_cycle,
                )
                .order_by("submitted_at")
                .first()
            )
            if first_application:
                ApprovalChain.objects.filter(pk=chain.pk).update(
                    opened_at=first_application.submitted_at
                )
        ApprovalApplication.objects.filter(pk=application.pk).update(
            chain_id=chain.pk
        )
        decision = ApprovalHistory.objects.filter(
            application_id=application.pk
        ).first()
        if decision:
            ApprovalApplication.objects.filter(pk=application.pk).update(
                reviewed_by_id=decision.actor_id,
                reviewed_at=decision.decided_at,
                review_comment=decision.comment,
            )
        for snapshot in application.snapshots:
            restored = ApplicationSnapshot.objects.create(
                application_id=application.pk,
                ticket_id=application.stage_id,
                kind=snapshot.get("kind") or "evidence",
                output_type=snapshot.get("output_type", ""),
                reference=snapshot.get("reference", ""),
                version_id=snapshot.get("version_id", ""),
                content_hash=snapshot.get("content_hash", ""),
                commit_sha=snapshot.get("commit_sha", ""),
                artifact_id=snapshot.get("artifact_id", ""),
                artifact_uri=snapshot.get("artifact_uri", ""),
                artifact_hash=snapshot.get("artifact_hash", ""),
                pipeline_id=snapshot.get("pipeline_id"),
                mr_iid=snapshot.get("mr_iid"),
                mr_url=snapshot.get("mr_url", ""),
                parsed_metadata=snapshot.get("parsed_metadata") or {},
            )
            if snapshot.get("created_at"):
                ApplicationSnapshot.objects.filter(pk=restored.pk).update(
                    created_at=snapshot["created_at"]
                )


class Migration(migrations.Migration):

    dependencies = [
        ("tickets", "0016_alter_applicationsnapshot_output_type_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RenameModel(
            old_name="AuditEvent",
            new_name="UpdateHistory",
        ),
        migrations.RenameModel(
            old_name="EntityFieldHistory",
            new_name="HistoryDetail",
        ),
        migrations.RenameField(
            model_name="historydetail",
            old_name="audit_event",
            new_name="update_history",
        ),
        migrations.CreateModel(
            name="ApprovalHistory",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "decision",
                    models.CharField(
                        choices=[("approved", "承認"), ("rejected", "却下")],
                        max_length=20,
                        verbose_name="判断",
                    ),
                ),
                ("comment", models.TextField(blank=True, verbose_name="判断コメント")),
                ("decided_at", models.DateTimeField(auto_now_add=True, verbose_name="判断日時")),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="approval_history",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="確認者",
                    ),
                ),
                (
                    "application",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="approval_history",
                        to="tickets.approvalapplication",
                        verbose_name="承認申請",
                    ),
                ),
            ],
            options={"ordering": ["decided_at", "id"]},
        ),
        migrations.AlterField(
            model_name="applicationsnapshot",
            name="application",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="legacy_snapshots",
                to="tickets.approvalapplication",
                verbose_name="承認申請",
            ),
        ),
        migrations.AddField(
            model_name="approvalapplication",
            name="chain_closed_at",
            field=models.DateTimeField(blank=True, null=True, verbose_name="チェーンクローズ日時"),
        ),
        migrations.AddField(
            model_name="approvalapplication",
            name="chain_closed_reason",
            field=models.CharField(blank=True, max_length=30, verbose_name="チェーンクローズ理由"),
        ),
        migrations.AddField(
            model_name="approvalapplication",
            name="chain_cycle",
            field=models.PositiveIntegerField(default=1, verbose_name="申請チェーンサイクル"),
        ),
        migrations.AddField(
            model_name="approvalapplication",
            name="chain_status",
            field=models.CharField(
                choices=[("open", "申請中"), ("closed", "クローズ")],
                default="open",
                max_length=20,
                verbose_name="申請チェーン状態",
            ),
        ),
        migrations.AddField(
            model_name="approvalapplication",
            name="snapshots",
            field=models.JSONField(blank=True, default=list, verbose_name="申請時スナップショット"),
        ),
        migrations.AddField(
            model_name="approvalapplication",
            name="stage",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="approval_applications",
                to="tickets.ticket",
                verbose_name="工程チケット",
            ),
        ),
        migrations.RunPython(migrate_approval_records, restore_approval_records),
        migrations.AlterField(
            model_name="approvalapplication",
            name="stage",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="approval_applications",
                to="tickets.ticket",
                verbose_name="工程チケット",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="approvalapplication",
            name="uniq_chain_application_no",
        ),
        migrations.RemoveField(model_name="approvalapplication", name="chain"),
        migrations.RemoveField(model_name="approvalapplication", name="review_comment"),
        migrations.RemoveField(model_name="approvalapplication", name="reviewed_at"),
        migrations.RemoveField(model_name="approvalapplication", name="reviewed_by"),
        migrations.DeleteModel(name="ApplicationSnapshot"),
        migrations.DeleteModel(name="ApprovalChain"),
        migrations.AddConstraint(
            model_name="approvalapplication",
            constraint=models.UniqueConstraint(
                fields=("stage", "chain_cycle", "application_no"),
                name="uniq_stage_cycle_application_no",
            ),
        ),
        migrations.AddConstraint(
            model_name="approvalhistory",
            constraint=models.UniqueConstraint(
                fields=("application",),
                name="uniq_approval_history_application",
            ),
        ),
    ]
