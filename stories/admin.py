from django.contrib import admin

from .models import Evaluation, Story, TestCase, TestResult, TestRun

admin.site.register(Evaluation)
admin.site.register(Story)
admin.site.register(TestCase)
admin.site.register(TestRun)
admin.site.register(TestResult)
