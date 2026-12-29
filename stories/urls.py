from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("stories/", views.story_list, name="story_list"),
    path("stories/draft/", views.story_draft, name="story_draft"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("evaluations/", views.evaluation_list, name="evaluation_list"),
    path("evaluations/<int:pk>/", views.evaluation_detail, name="evaluation_detail"),
    path("stories/new/", views.story_create, name="story_create"),
    path("stories/<int:pk>/", views.story_detail, name="story_detail"),
    path("stories/<int:pk>/history/", views.story_history, name="story_history"),
    path("stories/<int:pk>/edit/", views.story_edit, name="story_edit"),
    path("stories/<int:pk>/generate/", views.story_generate, name="story_generate"),
    path("stories/<int:pk>/approve-all/", views.story_approve_all, name="story_approve_all"),
    path("stories/<int:pk>/script/", views.story_script, name="story_script"),
    path("stories/<int:pk>/run/", views.story_run, name="story_run"),
    path("runs/<int:pk>/", views.run_detail, name="run_detail"),
    path("runs/<int:pk>/analyze/", views.run_analyze, name="run_analyze"),
    path("cases/<int:pk>/status/", views.case_set_status, name="case_set_status"),
    path("cases/<int:pk>/edit/", views.case_edit, name="case_edit"),
    path("stories/<int:pk>/delete/", views.story_delete, name="story_delete"),
]
