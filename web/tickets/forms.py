from django import forms
from django.forms import BaseInlineFormSet, inlineformset_factory
from .models import ProcessTemplate, ProcessTemplatePhase, Ticket, UpstreamRepository


class TicketCreateForm(forms.ModelForm):
    upstream_repo = forms.ModelChoiceField(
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

    class Meta:
        model = Ticket
        fields = (
            "title",
            "description",
            "due_date",
            "template",
            "upstream_repo",
            "target_namespace",
            "assignees",
            "reviewers",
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
        repo = cleaned_data.get("upstream_repo")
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


class TicketAssigneesForm(forms.ModelForm):
    class Meta:
        model = Ticket
        fields = ("assignees",)
        widgets = {
            "assignees": forms.CheckboxSelectMultiple(),
        }


class TicketReviewersForm(forms.ModelForm):
    class Meta:
        model = Ticket
        fields = ("reviewers",)
        widgets = {
            "reviewers": forms.CheckboxSelectMultiple(),
        }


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


class ProcessTemplatePhaseForm(forms.ModelForm):
    # まだ保存されていない工程同士でも差し戻し先を選べるよう、種別コードで選択させる
    reject_to_type = forms.ChoiceField(
        label="差し戻し先工程",
        required=False,
        choices=[("", "（なし）")] + ProcessTemplatePhase.PHASE_TYPE_CHOICES,
    )

    class Meta:
        model = ProcessTemplatePhase
        fields = ("order", "phase_type")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.reject_to_phase:
            self.fields["reject_to_type"].initial = self.instance.reject_to_phase.phase_type


class BaseProcessTemplatePhaseFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        orders = set()
        phase_types = set()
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


ProcessTemplatePhaseFormSet = inlineformset_factory(
    ProcessTemplate,
    ProcessTemplatePhase,
    form=ProcessTemplatePhaseForm,
    formset=BaseProcessTemplatePhaseFormSet,
    fk_name="template",
    extra=7,
    can_delete=True,
)