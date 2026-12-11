import re
import secrets
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q, Sum
from django.utils import timezone


def normalize_phone(value):
    """Digits only, so "+998 90 123-45-67" and "998901234567" match."""
    digits = re.sub(r"\D", "", value or "")
    # Local numbers written without the country code ("90 123 45 67").
    if len(digits) == 9:
        digits = "998" + digits
    return digits


class StaffProfile(models.Model):
    class Role(models.TextChoices):
        EMPLOYEE = "employee", "Xodim"
        DIRECTOR = "director", "Direktor"
        ADMINISTRATOR = "administrator", "Administrator"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name="Xodim",
        on_delete=models.CASCADE,
        related_name="staff_profile",
    )
    role = models.CharField(
        "Lavozimi",
        max_length=20,
        choices=Role.choices,
        default=Role.EMPLOYEE,
    )
    telegram_chat_id = models.CharField("Telegram chat ID", max_length=32, blank=True)
    telegram_link_token = models.CharField(
        "Telegram ulash kodi", max_length=32, blank=True, editable=False
    )

    class Meta:
        verbose_name = "Xodim roli"
        verbose_name_plural = "Xodim rollari"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        is_staff = self.role == self.Role.ADMINISTRATOR or self.user.is_superuser
        if self.user.is_staff != is_staff:
            self.user.is_staff = is_staff
            self.user.save(update_fields=["is_staff"])

    def new_telegram_token(self):
        self.telegram_link_token = secrets.token_urlsafe(16)[:24]
        self.save(update_fields=["telegram_link_token"])
        return self.telegram_link_token

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} — {self.get_role_display()}"


def get_staff_role(user):
    if user.is_superuser:
        return StaffProfile.Role.ADMINISTRATOR
    try:
        return user.staff_profile.role
    except StaffProfile.DoesNotExist:
        return StaffProfile.Role.EMPLOYEE


class Car(models.Model):
    class Status(models.TextChoices):
        IN_STOCK = "Omborda", "Omborda"
        RESERVED = "Band qilingan", "Band qilingan"
        SOLD = "Sotilgan", "Sotilgan"

    model_name = models.CharField("Model", max_length=100)
    color = models.CharField("Rang", max_length=60)
    trim = models.CharField("Komplektatsiya", max_length=100, blank=True)
    year = models.PositiveSmallIntegerField("Ishlab chiqarilgan yili", null=True, blank=True)
    vin = models.CharField("VIN", max_length=17, blank=True)
    price = models.DecimalField("Narxi", max_digits=14, decimal_places=2)
    status = models.CharField(
        "Holati", max_length=20, choices=Status.choices, default=Status.IN_STOCK
    )

    class Meta:
        ordering = ["model_name", "color"]
        verbose_name = "Avtomobil"
        verbose_name_plural = "Avtomobillar"
        constraints = [
            models.UniqueConstraint(
                fields=["vin"], condition=~Q(vin=""), name="unique_car_vin"
            )
        ]

    def __str__(self):
        return f"{self.model_name} — {self.color}"

    @property
    def full_title(self):
        parts = [self.model_name]
        if self.trim:
            parts.append(self.trim)
        if self.year:
            parts.append(str(self.year))
        return f"{' '.join(parts)} — {self.color}"


class Customer(models.Model):
    class Source(models.TextChoices):
        WALK_IN = "walk_in", "Salonga o‘zi keldi"
        PHONE = "phone", "Qo‘ng‘iroq"
        INSTAGRAM = "instagram", "Instagram"
        TELEGRAM = "telegram", "Telegram"
        WEBSITE = "website", "Sayt"
        REFERRAL = "referral", "Tanish tavsiyasi"
        OTHER = "other", "Boshqa"

    name = models.CharField("Ism-familiya", max_length=150)
    phone = models.CharField("Telefon", max_length=30)
    phone_normalized = models.CharField(
        "Telefon (faqat raqam)", max_length=30, blank=True, db_index=True, editable=False
    )
    email = models.EmailField("Email", blank=True)
    address = models.CharField("Manzil", max_length=255, blank=True)
    source = models.CharField(
        "Qayerdan keldi", max_length=20, choices=Source.choices, blank=True
    )
    interested_car = models.ForeignKey(
        Car,
        verbose_name="Qiziqqan avtomobili",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="customers",
    )
    created_at = models.DateTimeField("Yaratilgan vaqt", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Mijoz"
        verbose_name_plural = "Mijozlar"

    def save(self, *args, **kwargs):
        self.phone_normalized = normalize_phone(self.phone)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "phone" in update_fields:
            kwargs["update_fields"] = {*update_fields, "phone_normalized"}
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Deal(models.Model):
    class Stage(models.TextChoices):
        NEW = "Yangi Lid", "Yangi Lid"
        CONTACTED = "Muloqot qilindi", "Muloqot qilindi"
        TEST_DRIVE = "Test-Drayv", "Test-Drayv"
        CONTRACT = "Shartnoma", "Shartnoma"
        SOLD = "Sotildi", "Sotildi"
        LOST = "Yo‘qotildi", "Yo‘qotildi"

    class LostReason(models.TextChoices):
        PRICE = "price", "Narx qimmatlik qildi"
        COMPETITOR = "competitor", "Boshqa salondan oldi"
        NO_CAR = "no_car", "Kerakli avtomobil yo‘q"
        CREDIT = "credit", "Kredit tasdiqlanmadi"
        POSTPONED = "postponed", "Fikridan qaytdi / keyinga qoldirdi"
        NO_ANSWER = "no_answer", "Aloqaga chiqmadi"
        OTHER = "other", "Boshqa sabab"

    class PaymentType(models.TextChoices):
        CASH = "cash", "To‘liq to‘lov"
        CREDIT = "credit", "Bank krediti"
        INSTALLMENT = "installment", "Bo‘lib to‘lash"
        LEASING = "leasing", "Lizing"

    # The sales funnel, in order. "Lost" sits outside it.
    PIPELINE = [
        Stage.NEW,
        Stage.CONTACTED,
        Stage.TEST_DRIVE,
        Stage.CONTRACT,
        Stage.SOLD,
    ]
    CLOSED_STAGES = {Stage.SOLD, Stage.LOST}
    # Stages in which the deal holds its car.
    CAR_HOLDING_STAGES = {Stage.CONTRACT, Stage.SOLD}

    customer = models.ForeignKey(
        Customer, verbose_name="Mijoz", on_delete=models.CASCADE, related_name="deals"
    )
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Menejer",
        on_delete=models.PROTECT,
        related_name="deals",
    )
    car = models.ForeignKey(
        Car,
        verbose_name="Avtomobil",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="deals",
    )
    stage = models.CharField(
        "Bosqich", max_length=30, choices=Stage.choices, default=Stage.NEW
    )
    total_price = models.DecimalField("Bitim summasi", max_digits=14, decimal_places=2)
    payment_type = models.CharField(
        "To‘lov turi",
        max_length=20,
        choices=PaymentType.choices,
        default=PaymentType.CASH,
    )
    lost_reason = models.CharField(
        "Yo‘qotish sababi", max_length=20, choices=LostReason.choices, blank=True
    )
    lost_comment = models.CharField("Izoh (yo‘qotish)", max_length=255, blank=True)
    created_at = models.DateTimeField("Yaratilgan vaqt", default=timezone.now)
    closed_at = models.DateTimeField("Yopilgan vaqt", null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
        verbose_name = "Bitim"
        verbose_name_plural = "Bitimlar"

    def __str__(self):
        return f"{self.customer.name} — {self.get_stage_display()}"

    @property
    def is_lost(self):
        return self.stage == self.Stage.LOST

    @property
    def is_closed(self):
        return self.stage in self.CLOSED_STAGES

    @property
    def next_stage(self):
        if self.stage not in self.PIPELINE:
            return None
        index = self.PIPELINE.index(self.stage)
        return self.PIPELINE[index + 1] if index + 1 < len(self.PIPELINE) else None

    @property
    def previous_stage(self):
        if self.stage not in self.PIPELINE:
            return None
        index = self.PIPELINE.index(self.stage)
        return self.PIPELINE[index - 1] if index > 0 else None

    @property
    def can_have_invoice(self):
        return self.stage in {self.Stage.CONTRACT, self.Stage.SOLD}

    @property
    def display_car(self):
        return self.car or self.customer.interested_car

    @property
    def paid_total(self):
        cached = getattr(self, "_paid_total", None)
        if cached is None:
            if "payments" in getattr(self, "_prefetched_objects_cache", {}):
                cached = sum((p.amount for p in self.payments.all()), Decimal("0"))
            else:
                cached = self.payments.aggregate(total=Sum("amount"))["total"] or Decimal("0")
            self._paid_total = cached
        return cached

    @property
    def remaining(self):
        return max(self.total_price - self.paid_total, Decimal("0"))

    @property
    def paid_percent(self):
        if not self.total_price:
            return 0
        return min(round(self.paid_total * 100 / self.total_price), 100)


class DealStageChange(models.Model):
    deal = models.ForeignKey(
        Deal, verbose_name="Bitim", on_delete=models.CASCADE, related_name="stage_changes"
    )
    from_stage = models.CharField("Oldingi bosqich", max_length=30, blank=True)
    to_stage = models.CharField("Yangi bosqich", max_length=30)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Kim o‘zgartirdi",
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    changed_at = models.DateTimeField("Vaqt", default=timezone.now)

    class Meta:
        ordering = ["-changed_at", "-pk"]
        verbose_name = "Bosqich o‘zgarishi"
        verbose_name_plural = "Bosqich o‘zgarishlari"

    def __str__(self):
        return f"{self.deal_id}: {self.from_stage or '—'} → {self.to_stage}"


class Payment(models.Model):
    class Method(models.TextChoices):
        CASH = "cash", "Naqd"
        CARD = "card", "Plastik karta"
        TRANSFER = "transfer", "Bank o‘tkazmasi"
        CREDIT = "credit", "Bank krediti"
        TRADE_IN = "trade_in", "Trade-in (eski avtomobil)"

    deal = models.ForeignKey(
        Deal, verbose_name="Bitim", on_delete=models.CASCADE, related_name="payments"
    )
    amount = models.DecimalField("Summa", max_digits=14, decimal_places=2)
    method = models.CharField("To‘lov usuli", max_length=20, choices=Method.choices)
    paid_at = models.DateField("To‘langan sana", default=timezone.localdate)
    comment = models.CharField("Izoh", max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Kiritgan",
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    created_at = models.DateTimeField("Kiritilgan vaqt", auto_now_add=True)

    class Meta:
        ordering = ["-paid_at", "-pk"]
        verbose_name = "To‘lov"
        verbose_name_plural = "To‘lovlar"

    def __str__(self):
        return f"{self.deal_id}: {self.amount}"


class Note(models.Model):
    customer = models.ForeignKey(
        Customer, verbose_name="Mijoz", on_delete=models.CASCADE, related_name="notes"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Muallif",
        on_delete=models.SET_NULL,
        null=True,
        related_name="crm_notes",
    )
    text = models.TextField("Izoh", max_length=2000)
    created_at = models.DateTimeField("Yozilgan vaqt", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "Izoh"
        verbose_name_plural = "Izohlar"

    def __str__(self):
        return f"{self.customer.name}: {self.text[:40]}"


class Task(models.Model):
    class Kind(models.TextChoices):
        CALL = "call", "Qo‘ng‘iroq"
        TEST_DRIVE = "test_drive", "Test-drayv"
        MEETING = "meeting", "Uchrashuv"
        OTHER = "other", "Boshqa"

    customer = models.ForeignKey(
        Customer, verbose_name="Mijoz", on_delete=models.CASCADE, related_name="tasks"
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Mas’ul",
        on_delete=models.CASCADE,
        related_name="crm_tasks",
    )
    kind = models.CharField("Turi", max_length=20, choices=Kind.choices, default=Kind.CALL)
    title = models.CharField("Vazifa", max_length=200)
    due_at = models.DateTimeField("Muddat")
    is_done = models.BooleanField("Bajarildi", default=False)
    reminder_sent_at = models.DateTimeField("Eslatma yuborilgan", null=True, blank=True)
    created_at = models.DateTimeField("Yaratilgan vaqt", auto_now_add=True)

    class Meta:
        ordering = ["is_done", "due_at", "pk"]
        verbose_name = "Vazifa"
        verbose_name_plural = "Vazifalar"

    def __str__(self):
        return self.title

    @property
    def is_overdue(self):
        return not self.is_done and self.due_at < timezone.now()


def document_upload_to(instance, filename):
    return f"documents/{timezone.now():%Y/%m}/{filename}"


class Document(models.Model):
    class Kind(models.TextChoices):
        INVOICE = "invoice", "Invoice"
        CONTRACT = "contract", "Shartnoma"
        PASSPORT = "passport", "Pasport nusxasi"
        OTHER = "other", "Boshqa hujjat"

    # Kinds a user may upload by hand; invoices and contracts are generated.
    UPLOAD_KINDS = [Kind.PASSPORT, Kind.CONTRACT, Kind.OTHER]

    deal = models.ForeignKey(
        Deal, verbose_name="Bitim", on_delete=models.CASCADE, related_name="documents"
    )
    kind = models.CharField("Turi", max_length=20, choices=Kind.choices, default=Kind.INVOICE)
    title = models.CharField("Nomi", max_length=200)
    file = models.FileField("Fayl", upload_to=document_upload_to)
    size = models.PositiveIntegerField("Hajmi (bayt)", default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Yaratgan",
        on_delete=models.SET_NULL,
        null=True,
        related_name="crm_documents",
    )
    created_at = models.DateTimeField("Yaratilgan vaqt", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "Hujjat"
        verbose_name_plural = "Hujjatlar"

    def __str__(self):
        return self.title


class SalesTarget(models.Model):
    """A manager's sales plan for one month."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Xodim",
        on_delete=models.CASCADE,
        related_name="sales_targets",
    )
    month = models.DateField("Oy (1-sana)")
    sales_count = models.PositiveIntegerField("Sotuvlar rejasi (dona)", default=0)
    revenue = models.DecimalField(
        "Tushum rejasi (so‘m)", max_digits=16, decimal_places=2, default=0
    )

    class Meta:
        ordering = ["-month", "user__username"]
        verbose_name = "Oylik reja"
        verbose_name_plural = "Oylik rejalar"
        constraints = [
            models.UniqueConstraint(fields=["user", "month"], name="unique_target_per_month")
        ]

    def __str__(self):
        return f"{self.user} — {self.month:%m.%Y}"


class AuditLog(models.Model):
    """Who changed what, for directors and administrators."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="Foydalanuvchi",
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    customer = models.ForeignKey(
        Customer,
        verbose_name="Mijoz",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    message = models.CharField("Amal", max_length=300)
    created_at = models.DateTimeField("Vaqt", default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "Jurnal yozuvi"
        verbose_name_plural = "Amallar jurnali"

    def __str__(self):
        return self.message
