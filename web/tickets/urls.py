from django.urls import path
from . import views

app_name = "tickets"

urlpatterns = [
    path("", views.ticket_list_view, name="list"),
    path("create/", views.ticket_create_view, name="create"),
]
