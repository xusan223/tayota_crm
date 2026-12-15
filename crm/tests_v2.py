"""Tests for the second release: lost deals, car reservation, payments, documents,
customer editing, KPI periods and plans, audit log, profile, password reset and
the Telegram bot."""

import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    AuditLog,
    Car,
    Customer,
    Deal,
    DealStageChange,
    Document,
    Payment,
    SalesTarget,
    StaffProfile,
    Task,
    normalize_phone,
)

TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix="crm-test-media-v2-")


@override_settings(MEDIA_ROOT=TEST_MEDIA_ROOT)
class Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(TEST_MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        User = get_user_model()
        self.employee = User.objects.create_user(username="employee", password="Old-pass-123!")
        self.other = User.objects.create_user(username="other")
        self.director = User.objects.create_user(username="director")
        self.director.staff_profile.role = StaffProfile.Role.DIRECTOR
        self.director.staff_profile.save()
        self.car = Car.objects.create(model_name="Camry", color="Oq", price="450000000")
        self.car2 = Car.objects.create(model_name="RAV4", color="Qora", price="520000000")
        self.customer = Customer.objects.create(name="Ali Valiyev", phone="+998 90 111-22-33")
        self.deal = Deal.objects.create(
            customer=self.customer, manager=self.employee, car=self.car,
            total_price="450000000",
        )
        self.other_customer = Customer.objects.create(name="Begona", phone="+998901112299")
        self.other_deal = Deal.objects.create(
            customer=self.other_customer, manager=self.other, total_price="1000"
        )

    def move(self, deal, stage, user=None, **extra):
        self.client.force_login(user or self.employee)
        return self.client.post(reverse("deal-stage", args=[deal.pk]), {"stage": stage, **extra})


class LostDealTests(Base):
    def test_lost_requires_reason(self):
        self.move(self.deal, Deal.Stage.LOST)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.stage, Deal.Stage.NEW)

    def test_lost_with_reason_closes_deal_and_reopen_restores_stage(self):
        self.move(self.deal, Deal.Stage.TEST_DRIVE)
        self.move(self.deal, Deal.Stage.LOST, lost_reason="price", lost_comment="Qimmat")
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.stage, Deal.Stage.LOST)
        self.assertEqual(self.deal.lost_reason, "price")
        self.assertIsNotNone(self.deal.closed_at)
        self.assertIsNone(self.deal.next_stage)

        self.client.post(reverse("deal-reopen", args=[self.deal.pk]))
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.stage, Deal.Stage.TEST_DRIVE)
        self.assertEqual(self.deal.lost_reason, "")
        self.assertIsNone(self.deal.closed_at)

    def test_stage_history_is_recorded(self):
        self.move(self.deal, Deal.Stage.CONTACTED)
        change = DealStageChange.objects.get(deal=self.deal)
        self.assertEqual((change.from_stage, change.to_stage), (Deal.Stage.NEW, Deal.Stage.CONTACTED))
        self.assertEqual(change.changed_by, self.employee)
        self.assertTrue(AuditLog.objects.filter(message__contains="Muloqot qilindi").exists())

    def test_lost_deals_are_listed_on_kanban_not_in_columns(self):
        self.move(self.deal, Deal.Stage.LOST, lost_reason="competitor")
        response = self.client.get(reverse("dashboard"))
        self.assertEqual([d.pk for d in response.context["lost_deals"]], [self.deal.pk])
        for column in response.context["stage_columns"]:
            self.assertNotIn(self.deal, column["deals"])


class CarReservationTests(Base):
    def test_contract_reserves_and_sale_sells_the_car(self):
        self.move(self.deal, Deal.Stage.CONTRACT)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.RESERVED)
        self.move(self.deal, Deal.Stage.SOLD)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.deal.refresh_from_db()
        self.assertIsNotNone(self.deal.closed_at)

    def test_moving_back_or_losing_releases_the_car(self):
        self.move(self.deal, Deal.Stage.CONTRACT)
        self.move(self.deal, Deal.Stage.TEST_DRIVE)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.IN_STOCK)

        self.move(self.deal, Deal.Stage.CONTRACT)
        self.move(self.deal, Deal.Stage.LOST, lost_reason="credit")
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.IN_STOCK)

    def test_car_held_by_another_deal_cannot_be_reserved_twice(self):
        second = Deal.objects.create(
            customer=self.other_customer, manager=self.employee, car=self.car, total_price="1"
        )
        self.move(self.deal, Deal.Stage.CONTRACT)
        self.move(second, Deal.Stage.CONTRACT)
        second.refresh_from_db()
        self.assertEqual(second.stage, Deal.Stage.NEW)

    def test_changing_car_moves_the_reservation(self):
        self.move(self.deal, Deal.Stage.CONTRACT)
        self.client.post(
            reverse("deal-edit", args=[self.deal.pk]),
            {"total_price": "520000000", "payment_type": "credit", "car": self.car2.pk},
        )
        self.car.refresh_from_db()
        self.car2.refresh_from_db()
        self.deal.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.IN_STOCK)
        self.assertEqual(self.car2.status, Car.Status.RESERVED)
        self.assertEqual(self.deal.total_price, Decimal("520000000"))
        self.assertEqual(self.deal.payment_type, "credit")


class LeadAndCustomerTests(Base):
    def lead(self, phone, user=None):
        self.client.force_login(user or self.employee)
        return self.client.post(reverse("dashboard"), {
            "name": "Yangi", "phone": phone, "interested_car": self.car.pk,
            "total_price": "100", "source": "instagram",
        })

    def test_phone_is_normalized(self):
        self.assertEqual(normalize_phone("90 111 22 33"), "998901112233")
        self.assertEqual(self.customer.phone_normalized, "998901112233")

    def test_duplicate_phone_of_own_customer_redirects_to_card(self):
        response = self.lead("998901112233")
        self.assertRedirects(response, reverse("customer-detail", args=[self.customer.pk]))
        self.assertEqual(Customer.objects.count(), 2)

    def test_duplicate_phone_of_foreign_customer_is_refused_without_revealing_card(self):
        response = self.lead("+998 (90) 111-22-99")
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(Customer.objects.count(), 2)

    def test_new_lead_records_source_car_and_history(self):
        self.lead("+998935550000")
        customer = Customer.objects.get(phone="+998935550000")
        deal = customer.deals.get()
        self.assertEqual(customer.source, "instagram")
        self.assertEqual(deal.car, self.car)
        self.assertTrue(deal.stage_changes.exists())

    def test_edit_customer(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("customer-edit", args=[self.customer.pk]), {
            "name": "Ali V.", "phone": "+998901112234", "email": "ali@example.com",
            "address": "Toshkent", "source": "referral", "interested_car": self.car2.pk,
        })
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.name, "Ali V.")
        self.assertEqual(self.customer.phone_normalized, "998901112234")
        self.assertEqual(self.customer.interested_car, self.car2)

    def test_edit_customer_rejects_duplicate_phone_and_foreign_card(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("customer-edit", args=[self.customer.pk]),
                         {"name": "X", "phone": "+998901112299"})
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.name, "Ali Valiyev")
        response = self.client.post(reverse("customer-edit", args=[self.other_customer.pk]),
                                    {"name": "X", "phone": "1234567"})
        self.assertEqual(response.status_code, 404)

    def test_second_deal_for_existing_customer(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("customer-add-deal", args=[self.customer.pk]),
                         {"total_price": "520000000", "car": self.car2.pk, "manager": self.other.pk})
        deals = self.customer.deals.order_by("pk")
        self.assertEqual(deals.count(), 2)
        self.assertEqual(deals.last().manager, self.employee)  # employees cannot assign others

    def test_employee_cannot_reassign_deal(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("deal-edit", args=[self.deal.pk]), {
            "total_price": "1", "payment_type": "cash", "car": self.car.pk, "manager": self.other.pk,
        })
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.manager, self.employee)

    def test_customers_are_paginated_and_phone_search_ignores_format(self):
        for number in range(30):
            Customer.objects.create(name=f"C{number}", phone=f"+99897000{number:04d}")
        self.client.force_login(self.director)
        page2 = self.client.get(reverse("dashboard"), {"page": 2})
        self.assertEqual(page2.context["customers"].number, 2)
        found = self.client.get(reverse("dashboard"), {"q": "90 111 22 33"})
        self.assertEqual([c.name for c in found.context["customers"]], ["Ali Valiyev"])


class PaymentTests(Base):
    def pay(self, amount, user=None):
        self.client.force_login(user or self.employee)
        return self.client.post(reverse("deal-add-payment", args=[self.deal.pk]),
                                {"amount": amount, "method": "cash", "paid_at": "2026-12-01"})

    def test_payments_add_up_and_overpayment_is_refused(self):
        self.pay("100000000")
        self.pay("50000000")
        self.pay("400000000")
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.paid_total, Decimal("150000000"))
        self.assertEqual(self.deal.remaining, Decimal("300000000"))
        self.assertEqual(self.deal.paid_percent, 33)

    def test_only_managers_delete_payments(self):
        self.pay("1000")
        payment = Payment.objects.get()
        response = self.client.post(reverse("payment-delete", args=[payment.pk]))
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.director)
        self.client.post(reverse("payment-delete", args=[payment.pk]))
        self.assertFalse(Payment.objects.exists())

    def test_foreign_deal_payment_is_not_found(self):
        self.client.force_login(self.employee)
        response = self.client.post(reverse("deal-add-payment", args=[self.other_deal.pk]),
                                    {"amount": "1", "method": "cash"})
        self.assertEqual(response.status_code, 404)


class DocumentTests(Base):
    def test_upload_and_download_image(self):
        self.client.force_login(self.employee)
        upload = SimpleUploadedFile("pasport.jpg", b"\xff\xd8\xff fake jpeg", content_type="image/jpeg")
        self.client.post(reverse("deal-upload", args=[self.deal.pk]),
                         {"kind": "passport", "file": upload})
        document = Document.objects.get()
        self.assertEqual(document.kind, "passport")
        response = self.client.get(reverse("document-download", args=[document.pk]))
        self.assertEqual(response["Content-Type"], "image/jpeg")

    def test_upload_rejects_unknown_extension(self):
        self.client.force_login(self.employee)
        upload = SimpleUploadedFile("virus.exe", b"MZ")
        self.client.post(reverse("deal-upload", args=[self.deal.pk]),
                         {"kind": "other", "file": upload})
        self.assertFalse(Document.objects.exists())

    def test_contract_pdf_for_contract_stage_only(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("deal-contract", args=[self.deal.pk]))
        self.assertFalse(Document.objects.exists())
        self.move(self.deal, Deal.Stage.CONTRACT)
        self.client.post(reverse("deal-contract", args=[self.deal.pk]))
        document = Document.objects.get()
        self.assertEqual(document.kind, Document.Kind.CONTRACT)
        with document.file.open("rb") as handle:
            self.assertTrue(handle.read().startswith(b"%PDF"))


class TaskEditTests(Base):
    def setUp(self):
        super().setUp()
        self.task = Task.objects.create(
            customer=self.customer, assignee=self.employee, title="Qo‘ng‘iroq",
            due_at=timezone.now() + timedelta(days=1), reminder_sent_at=timezone.now(),
        )

    def test_edit_resets_reminder_and_delete_removes(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("task-edit", args=[self.task.pk]),
                         {"title": "Uchrashuv", "kind": "meeting", "due_at": "2030-05-01T09:00"})
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Uchrashuv")
        self.assertIsNone(self.task.reminder_sent_at)
        self.client.post(reverse("task-delete", args=[self.task.pk]))
        self.assertFalse(Task.objects.exists())

    def test_other_employee_cannot_edit(self):
        self.client.force_login(self.other)
        response = self.client.post(reverse("task-delete", args=[self.task.pk]))
        self.assertEqual(response.status_code, 404)

    def test_calendar_shows_task(self):
        self.client.force_login(self.employee)
        response = self.client.get(reverse("dashboard"))
        titles = [task.title for week in response.context["calendar"]["weeks"]
                  for day in week for task in day["tasks"]]
        due = timezone.localtime(self.task.due_at).date()
        if due.month == timezone.localdate().month:
            self.assertIn("Qo‘ng‘iroq", titles)


class KpiTests(Base):
    def test_period_filter_counts_sales_by_closing_date(self):
        self.move(self.deal, Deal.Stage.SOLD)
        old = Deal.objects.create(
            customer=self.other_customer, manager=self.employee, total_price="10",
            stage=Deal.Stage.SOLD, created_at=timezone.now() - timedelta(days=400),
            closed_at=timezone.now() - timedelta(days=400),
        )
        self.client.force_login(self.director)
        all_time = self.client.get(reverse("dashboard")).context["kpi"]
        this_month = self.client.get(reverse("dashboard"), {"period": "month"}).context["kpi"]
        self.assertEqual(all_time["sales_count"], 2)
        self.assertEqual(this_month["sales_count"], 1)
        self.assertTrue(old.pk)

    def test_lost_reasons_and_sources_in_kpi(self):
        self.customer.source = "instagram"
        self.customer.save()
        self.move(self.deal, Deal.Stage.LOST, lost_reason="price")
        self.client.force_login(self.director)
        kpi = self.client.get(reverse("dashboard")).context["kpi"]
        self.assertEqual(kpi["lost_count"], 1)
        self.assertEqual(kpi["lost_chart"][0]["label"], "Narx qimmatlik qildi")
        self.assertIn("Instagram", [row["label"] for row in kpi["source_chart"]])
        self.assertEqual(kpi["active_deals"], 1)

    def test_director_saves_monthly_targets_and_sees_progress(self):
        self.move(self.deal, Deal.Stage.SOLD)
        self.client.force_login(self.director)
        month = timezone.localdate().strftime("%Y-%m")
        self.client.post(reverse("targets-save"), {
            "month": month, f"sales_{self.employee.pk}": "2",
            f"revenue_{self.employee.pk}": "900000000",
        })
        target = SalesTarget.objects.get(user=self.employee)
        self.assertEqual(target.sales_count, 2)
        plan = self.client.get(reverse("dashboard")).context["kpi"]["plan"]
        row = next(r for r in plan["rows"] if r["user"] == self.employee)
        self.assertEqual(row["sales"], 1)
        self.assertEqual(row["sales_pct"], 50)
        self.assertEqual(row["revenue_pct"], 50)

    def test_employee_cannot_save_targets(self):
        self.client.force_login(self.employee)
        response = self.client.post(reverse("targets-save"), {"month": "2026-12"})
        self.assertEqual(response.status_code, 403)


class AuditLogTests(Base):
    def test_director_sees_journal_employee_does_not(self):
        self.move(self.deal, Deal.Stage.CONTACTED)
        self.client.force_login(self.director)
        response = self.client.get(reverse("audit-log"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Muloqot qilindi")
        self.client.force_login(self.employee)
        self.assertEqual(self.client.get(reverse("audit-log")).status_code, 403)


class ProfileAndPasswordTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()

    def test_change_password(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("profile-password"), {
            "old_password": "Old-pass-123!",
            "new_password1": "Yangi-parol-2026",
            "new_password2": "Yangi-parol-2026",
        })
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.check_password("Yangi-parol-2026"))

    def test_profile_saves_email(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("profile"), {"first_name": "Aziz", "email": "aziz@example.com"})
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.email, "aziz@example.com")

    def test_reset_link_by_email_and_confirm(self):
        self.employee.email = "e@example.com"
        self.employee.save()
        response = self.client.post(reverse("password-reset"), {"username": "employee"})
        self.assertContains(response, "Tekshiring")
        self.assertEqual(len(mail.outbox), 1)
        link = next(line for line in mail.outbox[0].body.splitlines() if "/reset/" in line)
        path = link.split("testserver", 1)[1]
        page = self.client.get(path, follow=True)
        self.assertTrue(page.context["validlink"])
        self.client.post(page.redirect_chain[-1][0], {
            "new_password1": "Tiklangan-parol-77", "new_password2": "Tiklangan-parol-77",
        })
        self.employee.refresh_from_db()
        self.assertTrue(self.employee.check_password("Tiklangan-parol-77"))

    def test_reset_for_unknown_user_looks_the_same(self):
        response = self.client.post(reverse("password-reset"), {"username": "nobody"})
        self.assertContains(response, "Tekshiring")
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(TELEGRAM_BOT_TOKEN="t", TELEGRAM_BOT_USERNAME="crm_bot")
    def test_reset_link_prefers_telegram(self):
        self.employee.staff_profile.telegram_chat_id = "42"
        self.employee.staff_profile.save()
        with mock.patch("crm.telegram.call", return_value={"ok": True}) as call:
            self.client.post(reverse("password-reset"), {"username": "employee"})
        self.assertEqual(call.call_args.kwargs["chat_id"], "42")
        self.assertIn("/reset/", call.call_args.kwargs["text"])


@override_settings(TELEGRAM_BOT_TOKEN="t", TELEGRAM_BOT_USERNAME="crm_bot")
class TelegramWorkerTests(Base):
    def test_link_account_and_send_reminder_once(self):
        token = self.employee.staff_profile.new_telegram_token()
        sent = []

        def fake_call(method, **params):
            if method == "getUpdates":
                if "offset" in params:
                    return []
                return [{"update_id": 7, "message": {"chat": {"id": 555}, "text": f"/start {token}"}}]
            sent.append(params)
            return {"message_id": 1}

        Task.objects.create(customer=self.customer, assignee=self.employee, title="Qo‘ng‘iroq qilish",
                            due_at=timezone.now() + timedelta(minutes=30))
        with mock.patch("crm.telegram.call", side_effect=fake_call):
            call_command("telegram_worker", verbosity=0)
            call_command("telegram_worker", verbosity=0)

        self.employee.staff_profile.refresh_from_db()
        self.assertEqual(self.employee.staff_profile.telegram_chat_id, "555")
        reminders = [p for p in sent if "Eslatma" in p.get("text", "")]
        self.assertEqual(len(reminders), 1)
        self.assertIn("Ali Valiyev", reminders[0]["text"])

    def test_profile_shows_link_button(self):
        self.client.force_login(self.employee)
        self.client.post(reverse("profile-telegram"), {"action": "link"})
        response = self.client.get(reverse("profile"))
        self.assertContains(response, "https://t.me/crm_bot?start=")


class StaleLoginFormTests(TestCase):
    """Signing in rotates the CSRF token: a second submit must not show 403."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="stale-login", password="safe-test-password"
        )
        self.client = Client(enforce_csrf_checks=True)

    def post_login(self, token):
        return self.client.post(
            reverse("login"),
            {"username": "stale-login", "password": "safe-test-password",
             "csrfmiddlewaretoken": token},
        )

    def test_second_submit_after_login_goes_to_dashboard(self):
        self.client.get(reverse("login"))
        old_token = self.client.cookies["csrftoken"].value
        self.assertRedirects(self.post_login(old_token), reverse("dashboard"),
                             fetch_redirect_response=False)
        # Same form submitted again with the token from before signing in.
        self.client.cookies["csrftoken"] = old_token
        response = self.post_login(old_token)
        self.assertNotEqual(response.status_code, 403)
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)

    def test_stale_form_when_signed_out_reopens_login(self):
        response = self.post_login("stale-token-that-does-not-match-anything-0123456789")
        self.assertRedirects(response, f"{reverse('login')}?expired=1",
                             fetch_redirect_response=False)
        page = self.client.get(response["Location"])
        self.assertContains(page, "Sahifa eskirgan edi")

    def test_other_forms_still_reject_bad_token(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("profile"), {"csrfmiddlewaretoken": "bad"})
        self.assertEqual(response.status_code, 403)
