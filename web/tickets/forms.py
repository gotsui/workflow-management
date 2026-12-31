from django import forms
from django.contrib.auth import get_user_model
from django.forms import BaseInlineFormSet, inlineformset_factory
from .models import (
    ProcessTemplate,
    ProcessTemplatePhase,
    ProcessTemplatePhaseInput,
    ProcessTemplatePhaseOutput,
    Project,
    ProjectMember,
    PhaseMember,
    ProjectPhase,
    StageArtifact,
    UpstreamRepository,
)


class ProjectCreateForm(forms.ModelForm):
    upstream_repository = forms.ModelChoiceField(
        queryset=UpstreamRepository.objects.all(),
        label="本流リポジトリ",
        empty_label="--- 本流リポジトリを選択してください ---",
    )
    template = forms.ModelChoiceField(
        queryset=ProcessTemplate.objects.all(),
        label="工程テンプレート",
        required=False,
        empty_label="--- 工程テンプレートなし（単発チケット） ---",
    )
    assignees = forms.ModelMultipleChoiceField(
        queryset=get_user_model().objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
    )
    reviewers = forms.ModelMultipleChoiceField(
        queryset=get_user_model().objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
    )

    class Meta:
        model = Project
        fields = (
            "title",
            "description",
            "due_date",
            "template",
            "upstream_repository",
            "target_namespace",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "target_namespace": forms.TextInput(
                attrs={"placeholder": "dev-team"}
            ),
            "assignees": forms.CheckboxSelectMultiple(),
            "reviewers": forms.CheckboxSelectMultiple(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target_namespace"].required = False

    def clean(self):
        cleaned_data = super().clean()
        repo = cleaned_data.get("upstream_repository")
        ns = (cleaned_data.get("target_namespace") or "").strip().strip("/")

        if repo and not ns:
            if repo.default_target_namespace:
                cleaned_data["target_namespace"] = repo.default_target_namespace.strip().strip("/")
            else:
                self.add_error(
                    "target_namespace",
                    "Fork先ネームスペースを入力してください。",
                )
        else:
            cleaned_data["target_namespace"] = ns
        return cleaned_data


class ProjectAssigneesForm(forms.Form):
    assignees = forms.ModelMultipleChoiceField(
        queryset=get_user_model().objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
    )

    def __init__(self, *args, instance=None, role_owner=None, **kwargs):
        super().__init__(*args, **kwargs)
        owner = instance or role_owner
        self.instance = owner
        if owner is not None:
            self.fields["assignees"].initial = owner.assignees

    def save(self):
        users = self.cleaned_data["assignees"]
        owner = self.instance
        if isinstance(owner, Project):
            ProjectMember.objects.filter(project=owner, role="assignee").exclude(
                user__in=users
            ).delete()
            for user in users:
                ProjectMember.objects.get_or_create(
                    project=owner,
                    user=user,
                    role="assignee",
                )
        elif isinstance(owner, ProjectPhase):
            PhaseMember.objects.filter(phase=owner, role="assignee").exclude(
                user__in=users
            ).delete()
            for user in users:
                PhaseMember.objects.get_or_create(
                    phase=owner,
                    user=user,
                    role="assignee",
                )
        return owner


class ProjectReviewersForm(forms.Form):
    reviewers = forms.ModelMultipleChoiceField(
        queryset=get_user_model().objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
    )

    def __init__(self, *args, instance=None, role_owner=None, **kwargs):
        super().__init__(*args, **kwargs)
        owner = instance or role_owner
        self.instance = owner
        if owner is not None:
            self.fields["reviewers"].initial = owner.reviewers

    def save(self):
        users = self.cleaned_data["reviewers"]
        owner = self.instance
        if isinstance(owner, Project):
            ProjectMember.objects.filter(project=owner, role="reviewer").exclude(
                user__in=users
            ).delete()
            for user in users:
                ProjectMember.objects.get_or_create(
                    project=owner,
                    user=user,
                    role="reviewer",
                )
        elif isinstance(owner, ProjectPhase):
            PhaseMember.objects.filter(phase=owner, role="reviewer").exclude(
                user__in=users
            ).delete()
            for user in users:
                PhaseMember.objects.get_or_create(
                    phase=owner,
                    user=user,
                    role="reviewer",
                )
        return owner


class UpstreamRepositoryForm(forms.ModelForm):
    class Meta:
        model = UpstreamRepository
        fields = (
            "name",
            "gitlab_project_id",
            "gitlab_url",
            "default_target_namespace",
        )
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "例: 共通基盤システム"}),
            "gitlab_url": forms.URLInput(
                attrs={"placeholder": "http://localhost:40080/gitlab/root/ticket-system"}
            ),
            "default_target_namespace": forms.TextInput(
                attrs={"placeholder": "例: fork-group"}
            ),
        }

    def clean_default_target_namespace(self) -> str:
        return (self.cleaned_data.get("default_target_namespace") or "").strip().strip("/")


class ProcessTemplateForm(forms.ModelForm):
    class Meta:
        model = ProcessTemplate
        fields = ("name", "description")
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "例: 標準改修（詳細・単体省略）"}),
            "description": forms.Textarea(attrs={"rows": 2, "placeholder": "このテンプレートの適用基準"}),
        }


class ProcessTemplatePhaseOutputForm(forms.ModelForm):
    class Meta:
        model = ProcessTemplatePhaseOutput
        fields = ("output_type", "display_name", "is_required", "validation_rule")
        widgets = {
            "display_name": forms.TextInput(
                attrs={"placeholder": "例: 要件定義書"}
            ),
            "validation_rule": forms.Textarea(
                attrs={"rows": 2, "placeholder": '{"requires_hash": true}'}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.fields["output_type"].required = False
            self.fields["display_name"].required = False
            self.fields["is_required"].initial = False
            self.fields["validation_rule"].initial = ""

    def clean(self):
        cleaned_data = super().clean()
        output_type = cleaned_data.get("output_type")
        display_name = (cleaned_data.get("display_name") or "").strip()
        if not output_type and not display_name:
            return cleaned_data
        if not output_type:
            self.add_error("output_type", "成果物種別を選択してください。")
        if not display_name and output_type:
            display_name = dict(
                ProcessTemplatePhaseOutput.OUTPUT_TYPE_CHOICES
            ).get(output_type, "")
            cleaned_data["display_name"] = display_name
        if not display_name:
            self.add_error("display_name", "表示名を入力してください。")
        else:
            cleaned_data["display_name"] = display_name
        return cleaned_data


class ProcessTemplatePhaseInputForm(forms.ModelForm):
    class Meta:
        model = ProcessTemplatePhaseInput
        fields = ("input_type", "display_name", "is_required", "auto_inherit")
        widgets = {
            "display_name": forms.TextInput(
                attrs={"placeholder": "例: 要件定義書"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.fields["input_type"].required = False
            self.fields["display_name"].required = False
            self.fields["is_required"].initial = False

    def clean(self):
        cleaned_data = super().clean()
        input_type = cleaned_data.get("input_type")
        display_name = (cleaned_data.get("display_name") or "").strip()
        if not input_type and not display_name:
            return cleaned_data
        if not input_type:
            self.add_error("input_type", "成果物種別を選択してください。")
        if not display_name and input_type:
            cleaned_data["display_name"] = dict(
                ProcessTemplatePhaseInput.OUTPUT_TYPE_CHOICES
            ).get(input_type, "")
        if not cleaned_data.get("display_name"):
            self.add_error("display_name", "表示名を入力してください。")
        return cleaned_data


class StageArtifactForm(forms.ModelForm):
    OUTPUT_FIELDS = {
        "document_requirements": ("alfresco_node_id", "version_id", "content_hash"),
        "document_basic_design": ("alfresco_node_id", "version_id", "content_hash"),
        "document_detail_design": ("alfresco_node_id", "version_id", "content_hash"),
        "test_report": ("alfresco_node_id", "version_id", "content_hash"),
        "test_specification": ("alfresco_node_id", "version_id", "content_hash"),
        "source_code": ("commit_sha",),
        "build_artifact": (
            "commit_sha",
            "pipeline_id",
            "pipeline_url",
            "artifact_uri",
            "artifact_hash",
        ),
        "mr_develop_to_main": ("mr_iid", "mr_url", "commit_sha", "target_project_id"),
        "upstream_mr": ("mr_iid", "mr_url", "commit_sha", "target_project_id"),
        "evidence": ("artifact_uri", "artifact_hash", "pipeline_id", "pipeline_url"),
    }

    class Meta:
        model = StageArtifact
        fields = (
            "output_type",
            "alfresco_node_id",
            "version_id",
            "content_hash",
            "commit_sha",
            "pipeline_id",
            "pipeline_url",
            "artifact_uri",
            "artifact_hash",
            "mr_iid",
            "mr_url",
            "target_project_id",
            "metadata",
        )
        widgets = {
            "metadata": forms.Textarea(
                attrs={"rows": 2, "placeholder": "{}"}
            ),
        }

    def __init__(self, *args, output_choices=None, output_type=None, show_output_type=True, **kwargs):
        super().__init__(*args, **kwargs)
        if output_choices is not None:
            self.fields["output_type"].choices = [("", "---------"), *output_choices]
        self.show_output_type = show_output_type

        if not output_type and args:
            prefix = self.prefix
            if prefix:
                output_type = args[0].get(f"{prefix}-output_type")
            else:
                output_type = args[0].get("output_type")
        if not output_type and self.instance and self.instance.output_type:
            output_type = self.instance.output_type
        if not output_type:
            output_type = kwargs.get("initial", {}).get("output_type")

        if output_type:
            self.initial["output_type"] = output_type
            self.fields["output_type"].initial = output_type
            relevant_fields = set(self.OUTPUT_FIELDS.get(output_type, ("metadata",)))
            for field_name in list(self.fields):
                if field_name not in {"output_type", *relevant_fields}:
                    del self.fields[field_name]
            if not show_output_type:
                self.fields["output_type"].disabled = True


class ProcessTemplatePhaseForm(forms.ModelForm):
    reject_to_types = forms.MultipleChoiceField(
        label="差し戻し先候補",
        required=False,
        choices=ProcessTemplatePhase.PHASE_TYPE_CHOICES,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = ProcessTemplatePhase
        fields = ("order", "phase_type")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields["reject_to_types"].initial = list(
                self.instance.reject_to_phases.values_list("phase_type", flat=True)
            )


class BaseProcessTemplatePhaseFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        orders = set()
        phase_types = set()
        order_by_phase_type = {}
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            order = form.cleaned_data.get("order")
            ptype = form.cleaned_data.get("phase_type")
            if order in orders:
                raise forms.ValidationError("実施順序（order）が重複しています。")
            if ptype in phase_types:
                raise forms.ValidationError("同じ工程が重複して選択されています。")
            orders.add(order)
            phase_types.add(ptype)
            order_by_phase_type[ptype] = order

        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            phase_type = form.cleaned_data.get("phase_type")
            current_order = order_by_phase_type.get(phase_type)
            for reject_type in form.cleaned_data.get("reject_to_types", []):
                target_order = order_by_phase_type.get(reject_type)
                if (
                    current_order is None
                    or target_order is None
                    or target_order >= current_order
                ):
                    raise forms.ValidationError(
                        "差し戻し先候補は現在の工程より前の工程に設定してください。"
                    )


class BaseProcessTemplatePhaseOutputFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        output_types = set()
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            output_type = form.cleaned_data.get("output_type")
            if not output_type:
                continue
            if output_type in output_types:
                raise forms.ValidationError(
                    "同じ成果物種別が重複しています。"
                )
            output_types.add(output_type)


ProcessTemplatePhaseFormSet = inlineformset_factory(
    ProcessTemplate,
    ProcessTemplatePhase,
    form=ProcessTemplatePhaseForm,
    formset=BaseProcessTemplatePhaseFormSet,
    fk_name="template",
    extra=0,
    can_delete=True,
)

ProcessTemplatePhaseOutputFormSet = inlineformset_factory(
    ProcessTemplatePhase,
    ProcessTemplatePhaseOutput,
    form=ProcessTemplatePhaseOutputForm,
    formset=BaseProcessTemplatePhaseOutputFormSet,
    fk_name="template_phase",
    extra=0,
    max_num=100,
    can_delete=True,
)


class BaseProcessTemplatePhaseInputFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        input_types = set()
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            input_type = form.cleaned_data.get("input_type")
            if not input_type:
                continue
            if input_type in input_types:
                raise forms.ValidationError("同じ成果物種別が重複しています。")
            input_types.add(input_type)


ProcessTemplatePhaseInputFormSet = inlineformset_factory(
    ProcessTemplatePhase,
    ProcessTemplatePhaseInput,
    form=ProcessTemplatePhaseInputForm,
    formset=BaseProcessTemplatePhaseInputFormSet,
    fk_name="template_phase",
    extra=0,
    max_num=100,
    can_delete=True,
)