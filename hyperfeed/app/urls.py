from django.urls import path

from hyperfeed.app import views

urlpatterns = [
    path("", views.today, name="today"),
    path("d/<date:day>", views.day, name="day"),
    path("archive", views.archive, name="archive"),
    path("interests", views.interests, name="interests"),
    path("interests/<int:pk>", views.interest, name="interest"),
    path("items/<int:pk>/feedback", views.feedback, name="feedback"),
    path("runs/<date:day>", views.run, name="run"),
    path("healthz", views.healthz),
]
