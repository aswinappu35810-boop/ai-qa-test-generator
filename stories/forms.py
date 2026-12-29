from django import forms
from pydantic import TypeAdapter, ValidationError

from .models import Story, TestCase
from .schemas import CheckedRequest, SetupStep

_input = "field"


class StoryForm(forms.ModelForm):
    class Meta:
        model = Story
        fields = ["title", "description", "acceptance_criteria", "test_environment"]
        widgets = {
            "title": forms.TextInput(attrs={"class": _input}),
            "description": forms.Textarea(attrs={"class": _input, "rows": 5}),
            "acceptance_criteria": forms.Textarea(
                attrs={"class": _input, "rows": 6, "placeholder": "One criterion per line"}
            ),
            "test_environment": forms.Textarea(attrs={"class": _input, "rows": 4, "placeholder": "Facts the tests can rely on: how to create test data, response field names"}),
        }


class TestCaseForm(forms.ModelForm):
    steps = forms.CharField(
        help_text="One step per line",
        widget=forms.Textarea(attrs={"class": _input, "rows": 6}),
    )

    class Meta:
        model = TestCase
        fields = ["title", "type", "preconditions", "steps", "expected_result", "setup", "request"]
        widgets = {
            "title": forms.TextInput(attrs={"class": _input}),
            "type": forms.Select(attrs={"class": _input}),
            "preconditions": forms.Textarea(attrs={"class": _input, "rows": 3}),
            "expected_result": forms.Textarea(attrs={"class": _input, "rows": 3}),
            "setup": forms.Textarea(attrs={"class": _input + " font-mono text-xs", "rows": 8}),
            "request": forms.Textarea(attrs={"class": _input + " font-mono text-xs", "rows": 10}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["steps"] = "\n".join(self.instance.steps)

    def clean_steps(self):
        steps = [line.strip() for line in self.cleaned_data["steps"].splitlines() if line.strip()]
        if not steps:
            raise forms.ValidationError("Add at least one step.")
        return steps

    def clean_setup(self):
        return self._validated(TypeAdapter(list[SetupStep]), self.cleaned_data["setup"] or [])

    def clean_request(self):
        return self._validated(TypeAdapter(CheckedRequest), self.cleaned_data["request"])

    @staticmethod
    def _validated(adapter, value):
        try:
            return adapter.dump_python(adapter.validate_python(value))
        except ValidationError as e:
            raise forms.ValidationError(
                [f"{'.'.join(map(str, err['loc'])) or 'value'}: {err['msg']}" for err in e.errors()]
            )
