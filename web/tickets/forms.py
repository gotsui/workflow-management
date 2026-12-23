from django import forms
from .models import Ticket, UpstreamRepository


class TicketCreateForm(forms.ModelForm):
    upstream_repo = forms.ModelChoiceField(
        queryset=UpstreamRepository.objects.all(),
        label="本流リポジトリ",
        empty_label="--- 本流リポジトリを選択してください ---",
    )

    class Meta:
        model = Ticket
        fields = (
            "title",
            "description",
            "due_date",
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