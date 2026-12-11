from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import views


urlpatterns = [
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="crm/login.html"),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password-reset/", views.password_reset_request, name="password-reset"),
    path(
        "reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="crm/password_reset_confirm.html",
            success_url=reverse_lazy("password_reset_complete"),
        ),
        name="password_reset_confirm",
    ),
    path(
        "reset/done/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="crm/password_reset_complete.html"
        ),
        name="password_reset_complete",
    ),
    path("profile/", views.profile, name="profile"),
    path("profile/password/", views.change_password, name="profile-password"),
    path("profile/telegram/", views.telegram_link, name="profile-telegram"),
    path("", views.dashboard, name="dashboard"),
    path("journal/", views.audit_log, name="audit-log"),
    path("targets/", views.save_targets, name="targets-save"),
    path("customers/<int:pk>/", views.customer_detail, name="customer-detail"),
    path("customers/<int:pk>/edit/", views.edit_customer, name="customer-edit"),
    path("customers/<int:pk>/deals/", views.add_deal, name="customer-add-deal"),
    path("customers/<int:pk>/notes/", views.add_note, name="customer-add-note"),
    path("customers/<int:pk>/tasks/", views.add_task, name="customer-add-task"),
    path("deals/<int:pk>/stage/", views.change_deal_stage, name="deal-stage"),
    path("deals/<int:pk>/reopen/", views.reopen_deal, name="deal-reopen"),
    path("deals/<int:pk>/edit/", views.edit_deal, name="deal-edit"),
    path("deals/<int:pk>/invoice/", views.create_invoice, name="deal-invoice"),
    path("deals/<int:pk>/contract/", views.create_contract, name="deal-contract"),
    path("deals/<int:pk>/documents/", views.upload_document, name="deal-upload"),
    path("deals/<int:pk>/payments/", views.add_payment, name="deal-add-payment"),
    path("payments/<int:pk>/delete/", views.delete_payment, name="payment-delete"),
    path("documents/<int:pk>/", views.download_document, name="document-download"),
    path("tasks/<int:pk>/toggle/", views.toggle_task, name="task-toggle"),
    path("tasks/<int:pk>/edit/", views.edit_task, name="task-edit"),
    path("tasks/<int:pk>/delete/", views.delete_task, name="task-delete"),
    path("cars/", views.add_car, name="car-add"),
    path("cars/<int:pk>/", views.update_car, name="car-update"),
    path("export/excel/", views.export_excel, name="export-excel"),
]
