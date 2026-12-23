from django import forms
from .models import Ticket

class TicketCreateForm(forms.ModelForm):
    class Meta:
        model = Ticket
        fields = (
            "title",
            "description",
            "due_date",
            "source_project_url",
            "source_project_id",
            "target_namespace",
            "assignees",
            "reviewers",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "source_project_url": forms.URLInput(
                attrs={"placeholder": "http://localhost:40080/gitlab/root/ticket-system"}
            ),
            "target_namespace": forms.TextInput(
                attrs={"placeholder": "dev-team"}
            ),
            "assignees": forms.CheckboxSelectMultiple(),
            "reviewers": forms.CheckboxSelectMultiple(),
        }

    def clean_target_namespace(self) -> str:
        value = self.cleaned_data["target_namespace"].strip().strip("/")
        if not value:
            raise forms.ValidationError("Fork先ネームスペースを入力してください。")
        return value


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