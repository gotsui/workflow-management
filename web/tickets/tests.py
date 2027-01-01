import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse

from .tasks import enqueue_gitlab_fork
from .forms import (
    ProcessTemplatePhaseFormSet,
    ProcessTemplatePhaseInputFormSet,
    ProcessTemplatePhaseOutputForm,
    ProcessTemplatePhaseOutputFormSet,
    StageArtifactForm,
)
from .models import (
    ApprovalApplication,
    ApprovalHistory,
    MergeRequestTracking,
    Project,
    ProjectMember,
    PhaseMember,
    ProjectPhase,
    ProcessTemplate,
    ProcessTemplatePhase,
    ProcessTemplatePhaseInput,
    ProcessTemplatePhaseOutput,
    StageArtifact,
    ApplicationSnapshotItem,
    UpstreamRepository,
)


class ApprovalWorkflowTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.assignee = User.objects.create_user(
            username="assignee",
            password="pass",
        )
        self.reviewer = User.objects.create_user(
            username="reviewer",
            password="pass",
        )
        self.template = ProcessTemplate.objects.create(name="標準")
        first_phase = ProcessTemplatePhase.objects.create(
            template=self.template,
            order=1,
            phase_type="requirements",
        )
        second_phase = ProcessTemplatePhase.objects.create(
            template=self.template,
            order=2,
            phase_type="basic_design",
        )
        self.project = Project.objects.create(
            title="案件",
            reporter=self.assignee,
            template=self.template,
            status="in_progress",
        )
        ProjectMember.objects.create(project=self.project, user=self.assignee, role="assignee")
        ProjectMember.objects.create(project=self.project, user=self.reviewer, role="reviewer")
        self.first = ProjectPhase.objects.create(
            project=self.project,
            template_phase=first_phase,
            phase_type=first_phase.phase_type,
            sequence_no=first_phase.order,
            status="in_progress",
        )
        PhaseMember.objects.create(phase=self.first, user=self.assignee, role="assignee")
        PhaseMember.objects.create(phase=self.first, user=self.reviewer, role="reviewer")
        self.second = ProjectPhase.objects.create(
            project=self.project,
            template_phase=second_phase,
            phase_type=second_phase.phase_type,
            sequence_no=second_phase.order,
            status="not_started",
        )
        PhaseMember.objects.create(phase=self.second, user=self.assignee, role="assignee")
        PhaseMember.objects.create(phase=self.second, user=self.reviewer, role="reviewer")

    def test_submit_creates_chain_application_snapshot_and_audit(self):
        StageArtifact.objects.create(
            stage=self.first,
            output_type="document_requirements",
            alfresco_node_id="node-1",
            version_id="1",
            content_hash="hash-1",
        )
        self.assignee.is_staff = True
        self.assignee.save(update_fields=["is_staff"])
        self.client.login(username="assignee", password="pass")
        response = self.client.post(
            reverse("tickets:phase_submit_approval", args=[self.first.id]),
            {"comment": "要件を確定しました"},
        )
        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, "pending_approval")
        application = ApprovalApplication.objects.get(stage=self.first)
        self.assertEqual(application.comment, "要件を確定しました")
        self.assertTrue(application.snapshots)
        self.assertEqual(ApplicationSnapshotItem.objects.filter(application=application).count(), 1)
        self.assertEqual(application.chain_cycle, 1)
        self.assertTrue(
            self.first.stage_update_histories.filter(action="submitted").exists()
        )

    def test_gitlab_fork_task_uses_project_id(self):
        repository = UpstreamRepository.objects.create(
            name="本流",
            gitlab_url="http://gitlab.example.test/project",
            gitlab_project_id=101,
        )
        project = Project.objects.create(
            title="Fork案件",
            reporter=self.assignee,
            upstream_repository=repository,
            target_namespace="fork-group",
        )

        with patch("tickets.tasks.celery_app.send_task") as send_task:
            with self.captureOnCommitCallbacks(execute=True):
                enqueue_gitlab_fork(project)

        send_task.assert_called_once_with(
            "fork_gitlab_project",
            kwargs={
                "project_id": project.id,
                "source_project": "101",
                "target_namespace": "fork-group",
                "target_path": f"ticket-{project.id}",
                "assignees": [],
            },
        )

    def test_submit_snapshot_has_only_registered_requirements_document(self):
        StageArtifact.objects.create(
            stage=self.first,
            output_type="document_requirements",
            alfresco_node_id="node-1",
            version_id="1.0",
            content_hash="requirements-hash",
        )
        self.project.base_commit_sha = "a" * 40
        self.project.save(update_fields=["base_commit_sha"])

        self.client.login(username="assignee", password="pass")
        response = self.client.post(
            reverse("tickets:phase_submit_approval", args=[self.first.id]),
        )

        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        application = ApprovalApplication.objects.get(stage=self.first)
        self.assertEqual(application.snapshots, [{
            "artifact_role": "output",
            "kind": "document",
            "output_type": "document_requirements",
            "reference": "node-1",
            "version_id": "1.0",
            "content_hash": "requirements-hash",
            "commit_sha": "",
            "artifact_id": "node-1",
            "artifact_uri": "",
            "artifact_hash": "",
            "pipeline_id": None,
            "mr_iid": None,
            "mr_url": "",
            "parsed_metadata": {},
        }])

    def test_develop_to_main_mr_webhook_registers_manufacturing_output(self):
        self.project.forked_project_id = 17
        self.project.forked_url = "https://gitlab.example.test/fork-group/renamed-repo"
        self.project.save(update_fields=["forked_project_id", "forked_url"])
        coding_template_phase = ProcessTemplatePhase.objects.create(
            template=self.template,
            order=3,
            phase_type="coding",
        )
        coding_phase = ProjectPhase.objects.create(
            project=self.project,
            template_phase=coding_template_phase,
            phase_type="coding",
            sequence_no=3,
            status="in_progress",
        )
        PhaseMember.objects.create(
            phase=coding_phase,
            user=self.assignee,
            role="assignee",
        )
        ProcessTemplatePhaseOutput.objects.create(
            template_phase=coding_template_phase,
            output_type="mr_develop_to_main",
            display_name="MR（develop → main）",
        )
        ProcessTemplatePhaseOutput.objects.create(
            template_phase=coding_template_phase,
            output_type="source_code",
            display_name="ソースコード",
        )
        event = {
            "object_kind": "merge_request",
            "project": {
                "id": 17,
                "path_with_namespace": "fork-group/renamed-repo",
                "web_url": self.project.forked_url,
            },
            "object_attributes": {
                "action": "open",
                "source_branch": "develop",
                "target_branch": "main",
                "source_project_id": 17,
                "target_project_id": 17,
                "iid": 42,
                "url": "https://gitlab.example.test/project/-/merge_requests/42",
                "last_commit": {"id": "a" * 40},
            },
        }

        with patch.dict("os.environ", {"GITLAB_WEBHOOK_SECRET": "test-secret"}):
            response = self.client.post(
                reverse("tickets:gitlab_webhook"),
                data=json.dumps(event),
                content_type="application/json",
                HTTP_X_GITLAB_TOKEN="test-secret",
            )

        self.assertEqual(response.status_code, 200)
        artifact = StageArtifact.objects.get(
            stage=coding_phase,
            output_type="mr_develop_to_main",
        )
        self.assertEqual(artifact.mr_iid, 42)
        self.assertEqual(artifact.mr_url, event["object_attributes"]["url"])
        self.assertEqual(artifact.commit_sha, "a" * 40)
        self.assertEqual(artifact.status, "ready")
        source_artifact = StageArtifact.objects.get(
            stage=coding_phase,
            output_type="source_code",
        )
        self.assertEqual(source_artifact.commit_sha, "a" * 40)
        self.assertEqual(source_artifact.status, "ready")
        self.assertEqual(
            MergeRequestTracking.objects.get(
                project=self.project,
                purpose="develop_to_main",
                mr_iid=42,
            ).stage,
            coding_phase,
        )

        event["object_attributes"]["action"] = "update"
        event["object_attributes"]["last_commit"]["id"] = "b" * 40
        with patch.dict("os.environ", {"GITLAB_WEBHOOK_SECRET": "test-secret"}):
            response = self.client.post(
                reverse("tickets:gitlab_webhook"),
                data=json.dumps(event),
                content_type="application/json",
                HTTP_X_GITLAB_TOKEN="test-secret",
            )
        self.assertEqual(response.status_code, 200)
        artifact.refresh_from_db()
        self.assertEqual(artifact.commit_sha, "b" * 40)
        source_artifact.refresh_from_db()
        self.assertEqual(source_artifact.commit_sha, "b" * 40)
        self.assertEqual(
            StageArtifact.objects.filter(
                stage=coding_phase,
                output_type="mr_develop_to_main",
            ).count(),
            1,
        )

        self.client.login(username="assignee", password="pass")
        response = self.client.post(
            reverse("tickets:phase_submit_approval", args=[coding_phase.id]),
        )
        self.assertEqual(response.status_code, 302)
        application = ApprovalApplication.objects.get(stage=coding_phase)
        self.assertEqual(len(application.snapshots), 2)
        self.assertEqual(
            {snapshot["output_type"] for snapshot in application.snapshots},
            {"mr_develop_to_main", "source_code"},
        )

        event["object_attributes"]["action"] = "close"
        with patch.dict("os.environ", {"GITLAB_WEBHOOK_SECRET": "test-secret"}):
            response = self.client.post(
                reverse("tickets:gitlab_webhook"),
                data=json.dumps(event),
                content_type="application/json",
                HTTP_X_GITLAB_TOKEN="test-secret",
            )
        self.assertEqual(response.status_code, 200)
        artifact.refresh_from_db()
        self.assertEqual(artifact.status, "invalid")
        self.assertEqual(
            MergeRequestTracking.objects.get(
                project=self.project,
                purpose="develop_to_main",
                mr_iid=42,
            ).status,
            "closed",
        )

        event["object_attributes"]["action"] = "open"
        event["object_attributes"]["iid"] = 43
        event["object_attributes"]["url"] = (
            "https://gitlab.example.test/project/-/merge_requests/43"
        )
        event["object_attributes"]["last_commit"]["id"] = "c" * 40
        with patch.dict("os.environ", {"GITLAB_WEBHOOK_SECRET": "test-secret"}):
            response = self.client.post(
                reverse("tickets:gitlab_webhook"),
                data=json.dumps(event),
                content_type="application/json",
                HTTP_X_GITLAB_TOKEN="test-secret",
            )
        self.assertEqual(response.status_code, 200)
        artifact.refresh_from_db()
        self.assertEqual(artifact.mr_iid, 43)
        self.assertEqual(artifact.status, "ready")
        self.assertEqual(
            MergeRequestTracking.objects.filter(
                project=self.project,
                purpose="develop_to_main",
            ).count(),
            2,
        )

    def test_develop_pipeline_registers_source_and_build_outputs(self):
        self.project.forked_project_id = 17
        self.project.forked_url = "https://gitlab.example.test/fork-group/renamed-repo"
        self.project.save(update_fields=["forked_project_id", "forked_url"])
        coding_template_phase = ProcessTemplatePhase.objects.create(
            template=self.template,
            order=3,
            phase_type="coding",
        )
        coding_phase = ProjectPhase.objects.create(
            project=self.project,
            template_phase=coding_template_phase,
            phase_type="coding",
            sequence_no=3,
            status="in_progress",
        )
        PhaseMember.objects.create(
            phase=coding_phase,
            user=self.assignee,
            role="assignee",
        )
        ProcessTemplatePhaseOutput.objects.create(
            template_phase=coding_template_phase,
            output_type="source_code",
            display_name="ソースコード",
        )
        ProcessTemplatePhaseOutput.objects.create(
            template_phase=coding_template_phase,
            output_type="build_artifact",
            display_name="ビルド成果物",
        )
        event = {
            "object_kind": "pipeline",
            "project": {
                "id": 17,
                "path_with_namespace": "fork-group/renamed-repo",
                "web_url": self.project.forked_url,
            },
            "object_attributes": {
                "ref": "develop",
                "status": "success",
                "id": 123,
                "sha": "d" * 40,
            },
        }

        with patch.dict("os.environ", {"GITLAB_WEBHOOK_SECRET": "test-secret"}):
            response = self.client.post(
                reverse("tickets:gitlab_webhook"),
                data=json.dumps(event),
                content_type="application/json",
                HTTP_X_GITLAB_TOKEN="test-secret",
            )

        self.assertEqual(response.status_code, 200)
        source_artifact = StageArtifact.objects.get(
            stage=coding_phase,
            output_type="source_code",
        )
        build_artifact = StageArtifact.objects.get(
            stage=coding_phase,
            output_type="build_artifact",
        )
        self.assertEqual(source_artifact.commit_sha, "d" * 40)
        self.assertEqual(source_artifact.status, "ready")
        self.assertEqual(build_artifact.commit_sha, "d" * 40)
        self.assertEqual(build_artifact.pipeline_id, 123)
        self.assertEqual(
            build_artifact.artifact_uri,
            "https://gitlab.example.test/fork-group/renamed-repo/-/pipelines/123/builds",
        )
        self.assertEqual(build_artifact.status, "ready")

    def test_approve_closes_chain_and_starts_next_phase(self):
        self.client.login(username="assignee", password="pass")
        self.client.post(
            reverse("tickets:phase_submit_approval", args=[self.first.id]),
        )
        self.client.logout()
        self.client.login(username="reviewer", password="pass")
        response = self.client.post(
            reverse("tickets:phase_approve", args=[self.first.id]),
            {"comment": "承認します"},
        )
        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.status, "completed")
        self.assertEqual(self.second.status, "in_progress")
        application = ApprovalApplication.objects.get(stage=self.first)
        self.assertEqual(application.status, "approved")
        self.assertEqual(application.chain_status, "closed")
        self.assertEqual(application.chain_closed_reason, "completed")
        decision = ApprovalHistory.objects.get(application=application)
        self.assertEqual(decision.decision, "approved")
        self.assertEqual(decision.comment, "承認します")

    def test_reject_closes_chain_and_records_reason(self):
        self.client.login(username="assignee", password="pass")
        self.client.post(
            reverse("tickets:phase_submit_approval", args=[self.first.id]),
        )
        self.client.logout()
        self.client.login(username="reviewer", password="pass")
        self.client.post(
            reverse("tickets:phase_reject", args=[self.first.id]),
            {"comment": "要件の不足を修正してください"},
        )
        self.first.refresh_from_db()
        application = ApprovalApplication.objects.get(stage=self.first)
        self.assertEqual(application.status, "rejected")
        self.assertEqual(application.chain_status, "open")
        decision = ApprovalHistory.objects.get(application=application)
        self.assertEqual(decision.comment, "要件の不足を修正してください")
        self.assertEqual(self.first.status, "rejected")

    def test_reviewer_can_return_current_project_phase_to_configured_target(self):
        self.first.status = "completed"
        self.first.save(update_fields=["status"])
        self.second.status = "completed"
        self.second.save(update_fields=["status"])
        third_phase = ProcessTemplatePhase.objects.create(
            template=self.template,
            order=3,
            phase_type="coding",
        )
        current = ProjectPhase.objects.create(
            project=self.project,
            template_phase=third_phase,
            phase_type=third_phase.phase_type,
            sequence_no=third_phase.order,
            status="in_progress",
        )
        PhaseMember.objects.create(phase=current, user=self.reviewer, role="reviewer")
        third_phase.reject_to_phases.add(self.first.template_phase, self.second.template_phase)

        self.client.login(username="reviewer", password="pass")
        detail_response = self.client.get(
            reverse("tickets:detail", args=[self.project.id])
        )
        self.assertContains(detail_response, "現在工程: 3.")
        self.assertContains(detail_response, "選択した工程へ戻す")
        self.assertNotContains(detail_response, "工程目へ戻す")
        self.assertContains(
            detail_response,
            reverse("tickets:phase_return", args=[self.project.id]),
        )
        response = self.client.post(
            reverse("tickets:phase_return", args=[self.project.id]),
            {
                "target_phase_id": self.first.template_phase.id,
                "comment": "要件の見直しが必要",
            },
        )
        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        current.refresh_from_db()
        self.assertEqual(self.first.status, "in_progress")
        self.assertEqual(self.second.status, "not_started")
        self.assertEqual(current.status, "not_started")
        self.assertTrue(current.stage_update_histories.filter(action="returned").exists())

    def test_workflow_return_rejects_a_target_not_allowed_by_template(self):
        self.first.status = "completed"
        self.first.save(update_fields=["status"])
        self.second.status = "in_progress"
        self.second.save(update_fields=["status"])
        self.client.login(username="reviewer", password="pass")

        response = self.client.post(
            reverse("tickets:phase_return", args=[self.project.id]),
            {"target_phase_id": self.first.template_phase.id},
        )

        self.assertEqual(response.status_code, 400)
        self.second.refresh_from_db()
        self.assertEqual(self.second.status, "in_progress")

    def test_staff_can_change_assignees_for_an_individual_phase(self):
        replacement = get_user_model().objects.create_user(
            username="replacement",
            password="pass",
        )
        staff = get_user_model().objects.create_superuser(
            username="phase_admin",
            password="pass",
            email="phase-admin@example.com",
        )
        self.client.login(username=staff.username, password="pass")

        detail_response = self.client.get(
            reverse("tickets:detail", args=[self.project.id])
        )
        self.assertContains(detail_response, "担当者を変更")
        response = self.client.post(
            reverse("tickets:detail", args=[self.project.id]),
            {
                "action": "update_phase_assignees",
                "phase_id": str(self.first.id),
                "assignees": [str(replacement.id)],
            },
        )

        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        self.first.refresh_from_db()
        self.project.refresh_from_db()
        self.assertEqual(list(self.first.assignees.all()), [replacement])
        self.assertIn(replacement, self.project.assignees.all())
        self.assertIn(self.assignee, self.project.assignees.all())

    def test_non_staff_cannot_change_phase_assignees(self):
        self.client.login(username="assignee", password="pass")

        response = self.client.post(
            reverse("tickets:detail", args=[self.project.id]),
            {
                "action": "update_phase_assignees",
                "phase_id": str(self.first.id),
                "assignees": [],
            },
        )

        self.assertEqual(response.status_code, 403)
        self.assertIn(self.assignee, self.first.assignees.all())

    def test_template_reject_target_must_be_before_current_phase(self):
        data = QueryDict("", mutable=True)
        data.update({
            "phases-TOTAL_FORMS": "2",
            "phases-INITIAL_FORMS": "2",
            "phases-MIN_NUM_FORMS": "0",
            "phases-MAX_NUM_FORMS": "1000",
            "phases-0-id": str(self.first.template_phase.id),
            "phases-0-order": "1",
            "phases-0-phase_type": "requirements",
            "phases-1-id": str(self.second.template_phase.id),
            "phases-1-order": "2",
            "phases-1-phase_type": "basic_design",
        })
        data.setlist("phases-0-reject_to_types", ["basic_design"])
        formset = ProcessTemplatePhaseFormSet(
            data=data,
            instance=self.template,
        )

        self.assertFalse(formset.is_valid())
        self.assertIn(
            "差し戻し先候補は現在の工程より前の工程に設定してください。",
            formset.non_form_errors(),
        )

    def test_output_definitions_allow_all_fixed_output_types(self):
        formset = ProcessTemplatePhaseOutputFormSet(
            instance=self.first.template_phase,
            prefix="outputs",
        )
        self.assertEqual(formset.extra, 0)
        self.assertEqual(formset.max_num, 100)
        self.assertEqual(len(formset.forms), 0)

    def test_output_definitions_are_saved_from_template_edit_view(self):
        staff = get_user_model().objects.create_superuser(
            username="template_admin",
            password="pass",
            email="template@example.com",
        )
        self.client.login(username="template_admin", password="pass")

        data = {
            "name": self.template.name,
            "description": self.template.description,
            "is_active": "on",
            "phases-TOTAL_FORMS": "9",
            "phases-INITIAL_FORMS": "2",
            "phases-MIN_NUM_FORMS": "0",
            "phases-MAX_NUM_FORMS": "1000",
            "phases-0-id": str(self.first.template_phase.id),
            "phases-0-order": "1",
            "phases-0-phase_type": "requirements",
            "phases-1-id": str(self.second.template_phase.id),
            "phases-1-order": "2",
            "phases-1-phase_type": "basic_design",
        }
        for index in range(2, 9):
            data[f"phases-{index}-order"] = ""
            data[f"phases-{index}-phase_type"] = ""

        for phase in (self.first.template_phase, self.second.template_phase):
            prefix = f"outputs_{phase.id}"
            data[f"{prefix}-TOTAL_FORMS"] = "9"
            data[f"{prefix}-INITIAL_FORMS"] = "0"
            data[f"{prefix}-MIN_NUM_FORMS"] = "0"
            data[f"{prefix}-MAX_NUM_FORMS"] = "9"
            for index in range(9):
                data[f"{prefix}-{index}-output_type"] = ""
                data[f"{prefix}-{index}-display_name"] = ""
                data[f"{prefix}-{index}-validation_rule"] = ""

        first_prefix = f"outputs_{self.first.template_phase.id}"
        data[f"{first_prefix}-0-output_type"] = "evidence"
        data[f"{first_prefix}-0-display_name"] = "要件レビューエビデンス"
        data[f"{first_prefix}-0-is_required"] = "on"
        data[f"{first_prefix}-0-validation_rule"] = "{}"

        response = self.client.post(
            reverse(
                "tickets:process_template_edit",
                args=[self.template.id],
            ),
            data,
        )
        self.assertRedirects(response, reverse("tickets:manage"))
        self.assertTrue(
            ProcessTemplatePhaseOutput.objects.filter(
                template_phase=self.first.template_phase,
                output_type="evidence",
                display_name="要件レビューエビデンス",
            ).exists()
        )

        evidence = ProcessTemplatePhaseOutput.objects.get(
            template_phase=self.first.template_phase,
            output_type="evidence",
        )
        repeat_data = data.copy()
        repeat_data[f"{first_prefix}-INITIAL_FORMS"] = "1"
        repeat_data[f"{first_prefix}-0-id"] = str(evidence.id)
        repeat_data[f"{first_prefix}-0-output_type"] = "evidence"
        repeat_data[f"{first_prefix}-0-display_name"] = "要件レビューエビデンス更新"

        repeat_response = self.client.post(
            reverse(
                "tickets:process_template_edit",
                args=[self.template.id],
            ),
            repeat_data,
        )
        self.assertRedirects(repeat_response, reverse("tickets:manage"))
        self.assertEqual(
            ProcessTemplatePhaseOutput.objects.filter(
                template_phase=self.first.template_phase,
                output_type="evidence",
            ).count(),
            1,
        )

    def test_output_display_name_defaults_to_selected_choice_label(self):
        form = ProcessTemplatePhaseOutputForm(
            data={
                "output_type": "document_requirements",
                "display_name": "",
                "is_required": "on",
                "validation_rule": "{}",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["display_name"], "要件定義書")

    def test_template_edit_formsets_use_row_addition_mode(self):
        phase_formset = ProcessTemplatePhaseFormSet(instance=self.template)
        output_formset = ProcessTemplatePhaseOutputFormSet(instance=self.first.template_phase)
        input_formset = ProcessTemplatePhaseInputFormSet(instance=self.first.template_phase)
        self.assertEqual(phase_formset.extra, 0)
        self.assertEqual(output_formset.extra, 0)
        self.assertEqual(input_formset.extra, 0)

        self.assignee.is_staff = True
        self.assignee.save(update_fields=["is_staff"])
        self.client.login(username="assignee", password="pass")
        response = self.client.get(
            reverse("tickets:process_template_edit", args=[self.template.id])
        )
        self.assertContains(response, "工程行を追加")
        self.assertContains(response, "Output行を追加")
        self.assertContains(response, "Input行を追加")

    def test_output_type_is_selectable_from_fixed_choices(self):
        expected = {
            "document_requirements",
            "document_basic_design",
            "document_detail_design",
            "source_code",
            "build_artifact",
            "mr_develop_to_main",
            "test_report",
            "test_specification",
            "evidence",
            "upstream_mr",
        }
        definition_form = ProcessTemplatePhaseOutputForm()
        artifact_form = StageArtifactForm()
        definition_choices = {
            value for value, _ in definition_form.fields["output_type"].choices
            if value
        }
        artifact_choices = {
            value for value, _ in artifact_form.fields["output_type"].choices
            if value
        }
        self.assertEqual(definition_choices, expected)
        self.assertEqual(artifact_choices, expected)

    def test_search_finds_related_artifacts_by_build_reference_and_document_name(self):
        StageArtifact.objects.create(
            stage=self.first,
            output_type="document_basic_design",
            version_id="basic-design-v1",
            artifact_uri="https://files.example.test/basic-design.pdf",
        )
        StageArtifact.objects.create(
            stage=self.first,
            output_type="build_artifact",
            commit_sha="build-sha-123",
            artifact_hash="build-hash-456",
        )
        ApprovalApplication.objects.create(
            stage=self.first,
            submitted_by=self.assignee,
        )
        ApplicationSnapshotItem.objects.create(
            application=ApprovalApplication.objects.get(stage=self.first),
            output_type="build_artifact",
            kind="build",
            commit_sha="snapshot-sha-789",
            reference="pipeline-archive",
        )
        unrelated_project = Project.objects.create(
            title="無関係の案件",
            reporter=self.assignee,
            status="in_progress",
        )
        self.client.login(username="assignee", password="pass")

        response = self.client.get(
            reverse("tickets:search"),
            {"q": "build-sha-123"},
        )
        self.assertContains(response, self.project.title)
        self.assertContains(response, "基本設計書")
        self.assertNotContains(response, unrelated_project.title)

        response = self.client.get(
            reverse("tickets:search"),
            {"q": "基本設計書"},
        )
        self.assertContains(response, self.project.title)

        response = self.client.get(
            reverse("tickets:search"),
            {"q": "snapshot-sha-789"},
        )
        self.assertContains(response, "一致した申請時スナップショット")
        self.assertContains(response, "snapshot-sha-789")

    def test_stage_artifact_form_shows_only_fields_for_output_type(self):
        document_form = StageArtifactForm(
            output_type="document_requirements",
            show_output_type=False,
        )
        self.assertEqual(
            set(document_form.fields),
            {"output_type", "alfresco_node_id", "version_id", "content_hash"},
        )

        mr_form = StageArtifactForm(
            output_type="mr_develop_to_main",
            show_output_type=False,
        )
        self.assertEqual(
            set(mr_form.fields),
            {"output_type", "mr_iid", "mr_url", "commit_sha", "target_project_id"},
        )
        specification_form = StageArtifactForm(
            output_type="test_specification",
            show_output_type=False,
        )
        self.assertEqual(
            set(specification_form.fields),
            {"output_type", "alfresco_node_id", "version_id", "content_hash"},
        )

    def test_auto_inherited_input_is_not_manually_registered_and_is_copied(self):
        ProcessTemplatePhaseInput.objects.create(
            template_phase=self.second.template_phase,
            input_type="document_requirements",
            display_name="要件定義書",
            is_required=True,
            auto_inherit=True,
        )
        source = StageArtifact.objects.create(
            stage=self.first,
            artifact_role="output",
            output_type="document_requirements",
            alfresco_node_id="node-1",
            version_id="1.0",
            content_hash="hash-1",
            status="ready",
        )
        self.client.login(username="assignee", password="pass")

        response = self.client.post(
            reverse("tickets:detail", args=[self.project.id]),
            {
                "action": "register_stage_input",
                "phase_id": self.first.id,
                f"artifact_{self.first.id}-output_type": "document_requirements",
                f"artifact_{self.first.id}-alfresco_node_id": "node-manual",
                f"artifact_{self.first.id}-version_id": "1.0",
                f"artifact_{self.first.id}-content_hash": "manual",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            StageArtifact.objects.filter(
                stage=self.first,
                artifact_role="input",
                output_type="document_requirements",
            ).exists()
        )

        _inherit_module = __import__("tickets.views", fromlist=["_inherit_previous_phase_inputs"])
        _inherit_module._inherit_previous_phase_inputs(
            previous_phase=self.first,
            next_phase=self.second,
        )
        inherited = StageArtifact.objects.get(
            stage=self.second,
            artifact_role="input",
            output_type="document_requirements",
        )
        self.assertEqual(inherited.alfresco_node_id, source.alfresco_node_id)
        self.assertEqual(inherited.status, "ready")

    def test_stage_input_registration_and_detail_row(self):
        ProcessTemplatePhaseInput.objects.create(
            template_phase=self.first.template_phase,
            input_type="document_requirements",
            display_name="要件定義書",
            is_required=True,
        )
        self.client.login(username="assignee", password="pass")

        detail_response = self.client.get(
            reverse("tickets:detail", args=[self.project.id])
        )
        self.assertContains(detail_response, "工程Input登録欄")
        self.assertContains(detail_response, "未登録")

        response = self.client.post(
            reverse("tickets:detail", args=[self.project.id]),
            {
                "action": "register_stage_input",
                "phase_id": self.first.id,
                f"artifact_{self.first.id}-output_type": "document_requirements",
                f"artifact_{self.first.id}-alfresco_node_id": "node-input",
                f"artifact_{self.first.id}-version_id": "1.0",
                f"artifact_{self.first.id}-content_hash": "input-hash",
            },
        )
        self.assertRedirects(response, reverse("tickets:detail", args=[self.project.id]))
        artifact = StageArtifact.objects.get(
            stage=self.first,
            artifact_role="input",
            output_type="document_requirements",
        )
        self.assertEqual(artifact.alfresco_node_id, "node-input")

    def test_detail_shows_required_output_row_before_registration(self):
        ProcessTemplatePhaseOutput.objects.create(
            template_phase=self.first.template_phase,
            output_type="document_requirements",
            display_name="要件定義書",
            is_required=True,
        )
        self.client.login(username="assignee", password="pass")

        response = self.client.get(reverse("tickets:detail", args=[self.project.id]))

        self.assertContains(response, "要件定義書")
        self.assertContains(response, "必須")
        self.assertContains(response, "未登録")
        self.assertContains(response, "artifact_")

    def test_stage_artifact_registration_and_required_output_gate(self):
        definition = ProcessTemplatePhaseOutput.objects.create(
            template_phase=self.first.template_phase,
            output_type="document_requirements",
            display_name="要件定義書",
            is_required=True,
        )
        self.client.login(username="assignee", password="pass")
        response = self.client.post(
            reverse("tickets:detail", args=[self.project.id]),
            {
                "action": "register_stage_artifact",
                "phase_id": self.first.id,
                f"artifact_{self.first.id}-output_type": definition.output_type,
                f"artifact_{self.first.id}-alfresco_node_id": "node-123",
                f"artifact_{self.first.id}-version_id": "1.0",
                f"artifact_{self.first.id}-content_hash": "abc123",
                f"artifact_{self.first.id}-commit_sha": "",
                f"artifact_{self.first.id}-artifact_uri": "",
                f"artifact_{self.first.id}-metadata": "{}",
            },
        )
        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        artifact = StageArtifact.objects.get(
            stage=self.first,
            output_type="document_requirements",
        )
        self.assertEqual(artifact.status, "ready")
        self.assertEqual(artifact.alfresco_node_id, "node-123")
        self.assertEqual(artifact.content_hash, "abc123")

        detail_response = self.client.get(
            reverse("tickets:detail", args=[self.project.id])
        )
        self.assertContains(detail_response, "Output登録欄")
        self.assertContains(
            detail_response,
            f'name="artifact_{self.first.id}-output_type"',
        )

        artifact.status = "draft"
        artifact.save(update_fields=["status"])

        response = self.client.post(
            reverse("tickets:phase_submit_approval", args=[self.first.id]),
        )
        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        self.first.refresh_from_db()
        self.assertEqual(self.first.status, "pending_approval")

    def test_detail_integrates_member_updates(self):
        staff = get_user_model().objects.create_superuser(
            username="admin",
            password="pass",
            email="admin@example.com",
        )
        added = get_user_model().objects.create_user(
            username="added",
            password="pass",
        )
        self.client.login(username="admin", password="pass")
        response = self.client.get(
            reverse("tickets:detail", args=[self.project.id])
        )
        self.assertContains(response, "案件メンバーを編集")

        response = self.client.post(
            reverse("tickets:detail", args=[self.project.id]),
            {
                "action": "update_reviewers",
                "reviewers": [staff.id, added.id, self.reviewer.id],
            },
        )
        self.assertRedirects(
            response,
            reverse("tickets:detail", args=[self.project.id]),
        )
        self.assertEqual(
            set(self.project.reviewers.values_list("id", flat=True)),
            {staff.id, added.id, self.reviewer.id},
        )
