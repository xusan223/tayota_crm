import calendar
import mimetypes
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import PurePosixPath

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_encode
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from . import telegram
from .invoices import build_contract_pdf, build_invoice_pdf, contract_number, invoice_number
from .models import (
    AuditLog,
    Car,
    Customer,
    Deal,
    DealStageChange,
    Document,
    Note,
    Payment,
    SalesTarget,
    StaffProfile,
    Task,
    get_staff_role,
    normalize_phone,
)
from .services import (
    DealError,
    change_car,
    change_stage,
    log,
    record_new_deal,
    stage_before_lost,
    user_label,
)

DEAL_RELATED = ("customer", "customer__interested_car", "manager", "car")
CUSTOMERS_PER_PAGE = 25


# --------------------------------------------------------------------------
# Access rules: employees work only with their own deals and customers;
# directors and administrators see everything.
# --------------------------------------------------------------------------

def can_manage_all(user):
    return get_staff_role(user) in {
        StaffProfile.Role.DIRECTOR,
        StaffProfile.Role.ADMINISTRATOR,
    }


def is_director(user):
    return get_staff_role(user) == StaffProfile.Role.DIRECTOR


def visible_deals(user):
    deals = Deal.objects.select_related(*DEAL_RELATED)
    return deals if can_manage_all(user) else deals.filter(manager=user)


def visible_customers(user):
    customers = Customer.objects.select_related("interested_car")
    if can_manage_all(user):
        return customers
    return customers.filter(deals__manager=user).distinct()


def visible_tasks(user):
    tasks = Task.objects.select_related("customer", "assignee")
    return tasks if can_manage_all(user) else tasks.filter(assignee=user)


def active_users():
    return get_user_model().objects.filter(is_active=True).order_by(
        "first_name", "username"
    )


def redirect_back(request, default):
    target = request.POST.get("next", "")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect(default)


def customer_url(customer_id, anchor=""):
    url = reverse("customer-detail", args=[customer_id])
    return f"{url}#{anchor}" if anchor else url


def base_context(request):
    """Context used by every page built on crm/base.html."""
    role = get_staff_role(request.user)
    manage_all = can_manage_all(request.user)
    return {
        "role": role,
        "role_label": StaffProfile.Role(role).label,
        "can_assign_deals": manage_all,
        "can_manage_all": manage_all,
        "is_administrator": role == StaffProfile.Role.ADMINISTRATOR,
        "cars": Car.objects.all(),
        "managers": active_users() if manage_all else [request.user],
        "open_task_count": visible_tasks(request.user).filter(is_done=False).count(),
        "task_kinds": Task.Kind.choices,
        "customer_sources": Customer.Source.choices,
        "lost_reasons": Deal.LostReason.choices,
        "lost_stage": Deal.Stage.LOST.value,
        "payment_types": Deal.PaymentType.choices,
        "payment_methods": Payment.Method.choices,
        "upload_kinds": [(kind.value, kind.label) for kind in Document.UPLOAD_KINDS],
    }


def bar_rows(items, value_key):
    """Add a 0-100 ``pct`` to each item relative to the largest value."""
    largest = max((item[value_key] for item in items), default=0)
    for item in items:
        item["pct"] = round(item[value_key] * 100 / largest) if largest else 0
    return items


def parse_money(value, allow_zero=True):
    try:
        amount = Decimal(str(value).strip().replace(" ", ""))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or amount < 0 or (amount == 0 and not allow_zero):
        return None
    return amount


def parse_month(value):
    try:
        year, month = (int(part) for part in value.split("-"))
        return date(year, month, 1)
    except (AttributeError, TypeError, ValueError):
        return None


def month_bounds(first_day):
    """Aware datetimes for the start of ``first_day``'s month and the next one."""
    next_month = (first_day.replace(day=28) + timedelta(days=4)).replace(day=1)
    tz = timezone.get_current_timezone()
    return (
        timezone.make_aware(datetime.combine(first_day, datetime.min.time()), tz),
        timezone.make_aware(datetime.combine(next_month, datetime.min.time()), tz),
    )


def format_money(amount):
    return f"{amount:,.0f}".replace(",", " ")


# --------------------------------------------------------------------------
# Leads
# --------------------------------------------------------------------------

def find_duplicate(phone, exclude_pk=None):
    digits = normalize_phone(phone)
    customers = Customer.objects.filter(phone_normalized=digits)
    if exclude_pk:
        customers = customers.exclude(pk=exclude_pk)
    return customers.first()


def duplicate_message(request, duplicate):
    if visible_customers(request.user).filter(pk=duplicate.pk).exists():
        messages.error(
            request,
            f"Bu telefon raqami bilan mijoz bazada bor: “{duplicate.name}”. "
            "Yangi bitimni shu mijoz kartochkasidan oching.",
        )
        return customer_url(duplicate.pk)
    deal = duplicate.deals.select_related("manager").first()
    owner = f" Mas’ul menejer: {user_label(deal.manager)}." if deal else ""
    messages.error(
        request,
        f"Bu telefon raqami bilan mijoz bazada allaqachon bor.{owner} "
        "Takroriy mijoz ochilmadi — direktorga murojaat qiling.",
    )
    return None


def create_lead(request, can_assign):
    """Create a customer with a new deal. Returns where to redirect, if not back."""
    name = request.POST.get("name", "").strip()
    phone = request.POST.get("phone", "").strip()
    car_id = request.POST.get("interested_car", "").strip()
    manager_id = request.POST.get("manager", "").strip()
    source = request.POST.get("source", "").strip()

    if not name or not phone:
        messages.error(request, "Mijozning ismi va telefoni kiritilishi shart.")
        return None
    if len(normalize_phone(phone)) < 7:
        messages.error(request, "Telefon raqamini to‘g‘ri kiriting.")
        return None
    if source and source not in Customer.Source.values:
        source = ""

    try:
        car = Car.objects.get(pk=car_id) if car_id else None
        if can_assign:
            manager = get_user_model().objects.get(pk=manager_id, is_active=True)
        else:
            manager = request.user
        total_price = Decimal(request.POST.get("total_price", "").strip())
        if total_price < 0:
            raise InvalidOperation
    except (Car.DoesNotExist, get_user_model().DoesNotExist, InvalidOperation, ValueError):
        messages.error(
            request,
            "Avtomobil, faol menejer va to‘g‘ri bitim summasini tanlang.",
        )
        return None

    duplicate = find_duplicate(phone)
    if duplicate is not None:
        return duplicate_message(request, duplicate)

    with transaction.atomic():
        customer = Customer.objects.create(
            name=name, phone=phone, interested_car=car, source=source
        )
        deal = Deal.objects.create(
            customer=customer,
            manager=manager,
            car=car if car and car.status != Car.Status.SOLD else None,
            stage=Deal.Stage.NEW,
            total_price=total_price,
        )
        record_new_deal(deal, request.user)
    messages.success(request, "Yangi mijoz va lid muvaffaqiyatli qo‘shildi.")
    return None


# --------------------------------------------------------------------------
# Director KPI
# --------------------------------------------------------------------------

KPI_PERIODS = [
    ("month", "Shu oy"),
    ("last_month", "O‘tgan oy"),
    ("year", "Shu yil"),
    ("all", "Barcha vaqt"),
]


def period_bounds(period):
    today = timezone.localdate()
    if period == "month":
        return month_bounds(today.replace(day=1))
    if period == "last_month":
        last = today.replace(day=1) - timedelta(days=1)
        return month_bounds(last.replace(day=1))
    if period == "year":
        start, _ = month_bounds(today.replace(month=1, day=1))
        end, _ = month_bounds(today.replace(year=today.year + 1, month=1, day=1))
        return start, end
    return None, None


def closed_time(deal):
    return deal.closed_at or deal.created_at


def staff_name(user):
    return user.get_full_name() or user.username


def director_kpi(period="all", plan_month=None):
    start, end = period_bounds(period)

    def in_period(moment):
        return start is None or start <= moment < end

    deals = list(Deal.objects.select_related(*DEAL_RELATED))
    leads = [deal for deal in deals if in_period(deal.created_at)]
    sold = [
        deal for deal in deals
        if deal.stage == Deal.Stage.SOLD and in_period(closed_time(deal))
    ]
    lost = [
        deal for deal in deals
        if deal.stage == Deal.Stage.LOST and in_period(closed_time(deal))
    ]
    revenue = sum((deal.total_price for deal in sold), Decimal("0"))

    # Per-stage counts of the deals opened in the period.
    stage_counts = {}
    for deal in leads:
        stage_counts[deal.stage] = stage_counts.get(deal.stage, 0) + 1
    stage_chart = bar_rows(
        [{"label": label, "count": stage_counts.get(value, 0)}
         for value, label in Deal.Stage.choices],
        "count",
    )

    models = {}
    for deal in sold:
        car = deal.display_car
        label = car.model_name if car else "Tanlanmagan"
        row = models.setdefault(label, {"label": label, "count": 0, "revenue": Decimal("0")})
        row["count"] += 1
        row["revenue"] += deal.total_price
    model_chart = bar_rows(
        sorted(models.values(), key=lambda row: row["revenue"], reverse=True), "revenue"
    )

    reason_counts = {}
    for deal in lost:
        reason_counts[deal.lost_reason] = reason_counts.get(deal.lost_reason, 0) + 1
    lost_chart = bar_rows(
        sorted(
            [{"label": Deal.LostReason(reason).label if reason in Deal.LostReason.values
              else "Ko‘rsatilmagan", "count": count}
             for reason, count in reason_counts.items()],
            key=lambda row: row["count"],
            reverse=True,
        ),
        "count",
    )

    source_rows = {}
    for deal in leads:
        key = deal.customer.source
        row = source_rows.setdefault(key, {
            "label": Customer.Source(key).label if key in Customer.Source.values
            else "Ko‘rsatilmagan",
            "count": 0, "sales": 0,
        })
        row["count"] += 1
        if deal.stage == Deal.Stage.SOLD:
            row["sales"] += 1
    source_chart = bar_rows(
        sorted(source_rows.values(), key=lambda row: row["count"], reverse=True), "count"
    )
    for row in source_chart:
        row["conversion_rate"] = round(row["sales"] * 100 / row["count"], 1) if row["count"] else 0

    profiles = (
        StaffProfile.objects.filter(user__is_active=True)
        .exclude(role=StaffProfile.Role.ADMINISTRATOR)
        .select_related("user")
    )
    staff = []
    for profile in profiles:
        user_id = profile.user_id
        lead_count = sum(deal.manager_id == user_id for deal in leads)
        user_sold = [deal for deal in sold if deal.manager_id == user_id]
        staff.append({
            "profile": profile,
            "lead_count": lead_count,
            "sales_count": len(user_sold),
            "lost_count": sum(deal.manager_id == user_id for deal in lost),
            "conversion_rate": (
                round(len(user_sold) * 100 / lead_count, 1) if lead_count else 0
            ),
            "revenue": sum((deal.total_price for deal in user_sold), Decimal("0")),
        })
    staff.sort(key=lambda item: (
        -item["sales_count"], item["profile"].user.last_name, item["profile"].user.first_name
    ))

    return {
        "period": period,
        "period_label": dict(KPI_PERIODS).get(period, "Barcha vaqt"),
        "lead_count": len(leads),
        "sales_count": len(sold),
        "lost_count": len(lost),
        "active_deals": sum(deal.stage not in Deal.CLOSED_STAGES for deal in deals),
        "conversion_rate": round(len(sold) * 100 / len(leads), 1) if leads else 0,
        "revenue": revenue,
        "average_sale": revenue / len(sold) if sold else Decimal("0"),
        "staff": staff,
        "stage_chart": stage_chart,
        "model_chart": model_chart,
        "lost_chart": lost_chart,
        "source_chart": source_chart,
        "staff_chart": bar_rows(
            [{"label": staff_name(item["profile"].user), "count": item["sales_count"]}
             for item in staff],
            "count",
        ),
        "plan": sales_plan(deals, profiles, plan_month or timezone.localdate().replace(day=1)),
    }


def sales_plan(deals, profiles, month):
    start, end = month_bounds(month)
    targets = {
        target.user_id: target
        for target in SalesTarget.objects.filter(month=month)
    }
    rows = []
    totals = {"target_sales": 0, "target_revenue": Decimal("0"),
              "sales": 0, "revenue": Decimal("0")}
    for profile in profiles:
        user_sold = [
            deal for deal in deals
            if deal.manager_id == profile.user_id
            and deal.stage == Deal.Stage.SOLD
            and start <= closed_time(deal) < end
        ]
        target = targets.get(profile.user_id)
        target_sales = target.sales_count if target else 0
        target_revenue = target.revenue if target else Decimal("0")
        revenue = sum((deal.total_price for deal in user_sold), Decimal("0"))
        rows.append({
            "user": profile.user,
            "target_sales": target_sales,
            "target_revenue": target_revenue,
            "sales": len(user_sold),
            "revenue": revenue,
            "sales_pct": min(round(len(user_sold) * 100 / target_sales), 999) if target_sales else None,
            "revenue_pct": min(round(revenue * 100 / target_revenue), 999) if target_revenue else None,
        })
        totals["target_sales"] += target_sales
        totals["target_revenue"] += target_revenue
        totals["sales"] += len(user_sold)
        totals["revenue"] += revenue
    totals["revenue_pct"] = (
        min(round(totals["revenue"] * 100 / totals["target_revenue"]), 999)
        if totals["target_revenue"] else None
    )
    totals["sales_pct"] = (
        min(round(totals["sales"] * 100 / totals["target_sales"]), 999)
        if totals["target_sales"] else None
    )
    return {"month": month, "rows": rows, "totals": totals}


@require_POST
@login_required
def save_targets(request):
    if not is_director(request.user):
        raise PermissionDenied
    month = parse_month(request.POST.get("month", ""))
    if month is None:
        messages.error(request, "Reja oyini tanlang.")
        return redirect(reverse("dashboard") + "#kpi")
    saved = 0
    for user in active_users():
        sales = request.POST.get(f"sales_{user.pk}")
        revenue = request.POST.get(f"revenue_{user.pk}")
        if sales is None and revenue is None:
            continue
        try:
            sales_count = int(sales or 0)
        except ValueError:
            sales_count = -1
        revenue_amount = parse_money(revenue or "0")
        if sales_count < 0 or revenue_amount is None:
            messages.error(request, f"{staff_name(user)}: reja qiymatlari noto‘g‘ri.")
            continue
        SalesTarget.objects.update_or_create(
            user=user, month=month,
            defaults={"sales_count": sales_count, "revenue": revenue_amount},
        )
        saved += 1
    log(request.user, f"{month:%m.%Y} oyi uchun savdo rejasi saqlandi ({saved} xodim)")
    messages.success(request, f"{month:%m.%Y} oyi rejasi saqlandi.")
    return redirect(f"{reverse('dashboard')}?plan_month={month:%Y-%m}#kpi")


# --------------------------------------------------------------------------
# Task calendar
# --------------------------------------------------------------------------

MONTH_NAMES = [
    "", "Yanvar", "Fevral", "Mart", "Aprel", "May", "Iyun",
    "Iyul", "Avgust", "Sentabr", "Oktabr", "Noyabr", "Dekabr",
]


def task_calendar(user, month):
    start, end = month_bounds(month)
    tasks_by_day = {}
    for task in visible_tasks(user).filter(due_at__gte=start, due_at__lt=end).order_by("due_at"):
        tasks_by_day.setdefault(timezone.localtime(task.due_at).date(), []).append(task)
    today = timezone.localdate()
    weeks = [
        [
            {
                "date": day,
                "in_month": day.month == month.month,
                "is_today": day == today,
                "tasks": tasks_by_day.get(day, []),
            }
            for day in week
        ]
        for week in calendar.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month)
    ]
    previous_month = (month - timedelta(days=1)).replace(day=1)
    next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    return {
        "weeks": weeks,
        "title": f"{MONTH_NAMES[month.month]} {month.year}",
        "previous": f"{previous_month:%Y-%m}",
        "next": f"{next_month:%Y-%m}",
        "weekdays": ["Du", "Se", "Cho", "Pa", "Ju", "Sha", "Ya"],
    }


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------

@require_http_methods(["GET", "POST"])
@login_required
def dashboard(request):
    context = base_context(request)

    if request.method == "POST":
        target = create_lead(request, context["can_assign_deals"])
        return redirect(target or "dashboard")

    deals = list(visible_deals(request.user))
    pipeline_choices = [(value, Deal.Stage(value).label) for value in Deal.PIPELINE]
    query = request.GET.get("q", "").strip()
    customers = visible_customers(request.user)
    if query:
        digits = normalize_phone(query) if any(ch.isdigit() for ch in query) else ""
        condition = Q(name__icontains=query) | Q(phone__icontains=query)
        if len(digits) >= 3:
            condition |= Q(phone_normalized__contains=digits.removeprefix("998") or digits)
        customers = customers.filter(condition)
    customers_page = Paginator(customers, CUSTOMERS_PER_PAGE).get_page(request.GET.get("page"))
    open_tasks = visible_tasks(request.user).filter(is_done=False)
    calendar_month = parse_month(request.GET.get("month", "")) or timezone.localdate().replace(day=1)

    inventory = list(Car.objects.all())
    if context["can_manage_all"]:
        holders = {
            deal.car_id: deal
            for deal in Deal.objects.filter(
                stage__in=Deal.CAR_HOLDING_STAGES, car__isnull=False
            ).select_related("customer")
        }
        for car in inventory:
            car.holder = holders.get(car.pk)

    context.update(
        {
            "customers": customers_page,
            "query": query,
            "deals": deals,
            "stage_columns": [
                {
                    "value": stage_value,
                    "label": stage_label,
                    "deals": [deal for deal in deals if deal.stage == stage_value],
                }
                for stage_value, stage_label in pipeline_choices
            ],
            "lost_deals": [deal for deal in deals if deal.stage == Deal.Stage.LOST],
            "inventory": inventory,
            "stages": Deal.Stage.choices,
            "car_statuses": Car.Status.choices,
            "total_leads": len(deals),
            "total_sales": sum(deal.stage == Deal.Stage.SOLD for deal in deals),
            "cars_in_stock": Car.objects.filter(status=Car.Status.IN_STOCK).count(),
            "sales_revenue": sum(
                (deal.total_price for deal in deals if deal.stage == Deal.Stage.SOLD),
                Decimal("0"),
            ),
            "tasks": open_tasks,
            "upcoming_tasks": open_tasks[:4],
            "done_tasks": visible_tasks(request.user).filter(is_done=True).order_by("-due_at")[:10],
            "calendar": task_calendar(request.user, calendar_month),
            "now": timezone.now(),
        }
    )
    if context["role"] == StaffProfile.Role.DIRECTOR:
        period = request.GET.get("period", "all")
        if period not in dict(KPI_PERIODS):
            period = "all"
        plan_month = parse_month(request.GET.get("plan_month", ""))
        context["kpi"] = director_kpi(period, plan_month)
        context["kpi_periods"] = KPI_PERIODS
    return render(request, "crm/index.html", context)


# --------------------------------------------------------------------------
# Deals
# --------------------------------------------------------------------------

def deal_default_next(deal):
    return customer_url(deal.customer_id, f"deal-{deal.pk}")


@require_POST
@login_required
def change_deal_stage(request, pk):
    deal = get_object_or_404(visible_deals(request.user), pk=pk)
    stage = request.POST.get("stage", "")
    try:
        changed = change_stage(
            deal, stage, request.user,
            lost_reason=request.POST.get("lost_reason", ""),
            lost_comment=request.POST.get("lost_comment", ""),
        )
    except DealError as error:
        messages.error(request, str(error))
    else:
        if changed:
            messages.success(
                request,
                f"“{deal.customer.name}” bitimi “{deal.get_stage_display()}” bosqichiga o‘tkazildi.",
            )
    return redirect_back(request, reverse("dashboard") + "#kanban")


@require_POST
@login_required
def reopen_deal(request, pk):
    deal = get_object_or_404(visible_deals(request.user), pk=pk, stage=Deal.Stage.LOST)
    try:
        change_stage(deal, stage_before_lost(deal), request.user)
    except DealError as error:
        messages.error(request, str(error))
    else:
        messages.success(
            request, f"“{deal.customer.name}” bitimi qayta ochildi ({deal.get_stage_display()})."
        )
    return redirect_back(request, reverse("dashboard") + "#kanban")


@require_POST
@login_required
def edit_deal(request, pk):
    deal = get_object_or_404(visible_deals(request.user), pk=pk)
    total_price = parse_money(request.POST.get("total_price", ""))
    payment_type = request.POST.get("payment_type", deal.payment_type)
    car_id = request.POST.get("car", "").strip()
    car = Car.objects.filter(pk=car_id).first() if car_id else None
    if total_price is None or payment_type not in Deal.PaymentType.values or (car_id and car is None):
        messages.error(request, "Bitim summasi, to‘lov turi va avtomobilni to‘g‘ri kiriting.")
        return redirect_back(request, deal_default_next(deal))

    manager = deal.manager
    if can_manage_all(request.user) and request.POST.get("manager"):
        manager = active_users().filter(pk=request.POST["manager"]).first()
        if manager is None:
            messages.error(request, "Faol menejerni tanlang.")
            return redirect_back(request, deal_default_next(deal))

    try:
        with transaction.atomic():
            change_car(deal, car, request.user)
            changes = []
            if deal.total_price != total_price:
                changes.append(f"summa {format_money(deal.total_price)} → {format_money(total_price)}")
                deal.total_price = total_price
            if deal.payment_type != payment_type:
                deal.payment_type = payment_type
                changes.append(f"to‘lov turi: {deal.get_payment_type_display()}")
            if deal.manager_id != manager.pk:
                changes.append(f"menejer {user_label(deal.manager)} → {user_label(manager)}")
                deal.manager = manager
            deal.save(update_fields=["total_price", "payment_type", "manager"])
            if changes:
                log(request.user, f"Bitim #{deal.pk} tahrirlandi: " + "; ".join(changes), deal.customer)
    except DealError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"Bitim #{deal.pk} saqlandi.")
    return redirect_back(request, deal_default_next(deal))


@require_POST
@login_required
def add_deal(request, pk):
    customer = get_object_or_404(visible_customers(request.user), pk=pk)
    total_price = parse_money(request.POST.get("total_price", ""))
    car_id = request.POST.get("car", "").strip()
    car = Car.objects.filter(pk=car_id).first() if car_id else None
    manager = request.user
    if can_manage_all(request.user):
        manager = active_users().filter(pk=request.POST.get("manager") or request.user.pk).first()
    if total_price is None or manager is None or (car_id and car is None):
        messages.error(request, "Bitim summasi, avtomobil va menejerni to‘g‘ri kiriting.")
        return redirect("customer-detail", pk=customer.pk)
    with transaction.atomic():
        deal = Deal.objects.create(
            customer=customer,
            manager=manager,
            car=car if car and car.status != Car.Status.SOLD else None,
            total_price=total_price,
            stage=Deal.Stage.NEW,
        )
        record_new_deal(deal, request.user)
    messages.success(request, f"Yangi bitim #{deal.pk} ochildi.")
    return redirect(deal_default_next(deal))


def save_generated_document(deal, kind, title, filename, content, user):
    document = Document(deal=deal, kind=kind, title=title, size=len(content), created_by=user)
    document.file.save(filename, ContentFile(content), save=False)
    document.save()
    log(user, f"Hujjat yaratildi: {title}", deal.customer)
    return document


@require_POST
@login_required
def create_invoice(request, pk):
    deal = get_object_or_404(visible_deals(request.user), pk=pk)
    if not deal.can_have_invoice:
        messages.error(request, "Invoice faqat “Shartnoma” yoki “Sotildi” bosqichidagi bitim uchun yaratiladi.")
        return redirect_back(request, reverse("customer-detail", args=[deal.customer_id]))

    number = invoice_number(deal)
    save_generated_document(
        deal,
        Document.Kind.INVOICE,
        f"Invoice #{number} — {deal.customer.name}",
        f"invoice-{number}-{timezone.localtime():%Y%m%d%H%M%S}.pdf",
        build_invoice_pdf(deal, request.user),
        request.user,
    )
    messages.success(request, f"Invoice #{number} yaratildi va saqlandi.")
    return redirect_back(request, reverse("customer-detail", args=[deal.customer_id]))


@require_POST
@login_required
def create_contract(request, pk):
    deal = get_object_or_404(visible_deals(request.user), pk=pk)
    if not deal.can_have_invoice:
        messages.error(request, "Shartnoma faqat “Shartnoma” yoki “Sotildi” bosqichidagi bitim uchun tayyorlanadi.")
        return redirect_back(request, deal_default_next(deal))
    number = contract_number(deal)
    save_generated_document(
        deal,
        Document.Kind.CONTRACT,
        f"Shartnoma {number} — {deal.customer.name}",
        f"shartnoma-{number}-{timezone.localtime():%Y%m%d%H%M%S}.pdf",
        build_contract_pdf(deal, request.user),
        request.user,
    )
    messages.success(request, f"Shartnoma {number} tayyorlandi.")
    return redirect_back(request, deal_default_next(deal))


@require_POST
@login_required
def upload_document(request, pk):
    deal = get_object_or_404(visible_deals(request.user), pk=pk)
    upload = request.FILES.get("file")
    kind = request.POST.get("kind", "")
    title = request.POST.get("title", "").strip()[:200]
    extension = PurePosixPath(upload.name).suffix.lower() if upload else ""
    if upload is None or kind not in Document.UPLOAD_KINDS:
        messages.error(request, "Fayl va hujjat turini tanlang.")
    elif extension not in settings.DOCUMENT_ALLOWED_EXTENSIONS:
        messages.error(request, "Faqat PDF, JPG, PNG yoki Word fayl yuklash mumkin.")
    elif upload.size > settings.DOCUMENT_MAX_UPLOAD_BYTES:
        messages.error(request, "Fayl hajmi 8 MB dan oshmasligi kerak.")
    else:
        document = Document(
            deal=deal,
            kind=kind,
            title=title or f"{Document.Kind(kind).label} — {deal.customer.name}",
            size=upload.size,
            created_by=request.user,
        )
        document.file.save(upload.name, upload, save=False)
        document.save()
        log(request.user, f"Hujjat yuklandi: {document.title}", deal.customer)
        messages.success(request, "Hujjat yuklandi.")
    return redirect_back(request, deal_default_next(deal))


@require_GET
@login_required
def download_document(request, pk):
    document = get_object_or_404(
        Document.objects.filter(deal__in=visible_deals(request.user)), pk=pk
    )
    filename = PurePosixPath(document.file.name).name
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return FileResponse(
        document.file.open("rb"),
        as_attachment=True,
        filename=filename,
        content_type=content_type,
    )


# --------------------------------------------------------------------------
# Payments
# --------------------------------------------------------------------------

@require_POST
@login_required
def add_payment(request, pk):
    deal = get_object_or_404(visible_deals(request.user), pk=pk)
    amount = parse_money(request.POST.get("amount", ""), allow_zero=False)
    method = request.POST.get("method", "")
    paid_at = request.POST.get("paid_at", "")
    try:
        paid_on = date.fromisoformat(paid_at) if paid_at else timezone.localdate()
    except ValueError:
        paid_on = None
    if amount is None or method not in Payment.Method.values or paid_on is None:
        messages.error(request, "To‘lov summasi, usuli va sanasini to‘g‘ri kiriting.")
    elif amount > deal.remaining:
        messages.error(
            request,
            f"To‘lov bitim summasidan oshib ketadi. Qolgan summa: {format_money(deal.remaining)} so‘m.",
        )
    else:
        payment = Payment.objects.create(
            deal=deal,
            amount=amount,
            method=method,
            paid_at=paid_on,
            comment=request.POST.get("comment", "").strip()[:255],
            created_by=request.user,
        )
        log(
            request.user,
            f"Bitim #{deal.pk}: to‘lov {format_money(amount)} so‘m ({payment.get_method_display()})",
            deal.customer,
        )
        messages.success(request, f"{format_money(amount)} so‘m to‘lov qo‘shildi.")
    return redirect_back(request, deal_default_next(deal))


@require_POST
@login_required
def delete_payment(request, pk):
    if not can_manage_all(request.user):
        raise PermissionDenied
    payment = get_object_or_404(Payment.objects.select_related("deal__customer"), pk=pk)
    deal = payment.deal
    payment.delete()
    log(
        request.user,
        f"Bitim #{deal.pk}: {format_money(payment.amount)} so‘m to‘lov o‘chirildi",
        deal.customer,
    )
    messages.success(request, "To‘lov o‘chirildi.")
    return redirect_back(request, deal_default_next(deal))


# --------------------------------------------------------------------------
# Customers, notes and tasks
# --------------------------------------------------------------------------

@require_GET
@login_required
def customer_detail(request, pk):
    customer = get_object_or_404(visible_customers(request.user), pk=pk)
    context = base_context(request)
    context.update(
        {
            "customer": customer,
            "customer_deals": visible_deals(request.user)
            .filter(customer=customer)
            .prefetch_related(
                "documents",
                "documents__created_by",
                Prefetch("payments", queryset=Payment.objects.select_related("created_by")),
                Prefetch(
                    "stage_changes",
                    queryset=DealStageChange.objects.select_related("changed_by"),
                ),
            ),
            "notes": customer.notes.select_related("author"),
            "customer_tasks": customer.tasks.select_related("assignee"),
            "editable_task_ids": set(
                visible_tasks(request.user).filter(customer=customer).values_list("pk", flat=True)
            ),
            "stages": Deal.Stage.choices,
            "today": timezone.localdate(),
            "now": timezone.now(),
        }
    )
    return render(request, "crm/customer_detail.html", context)


@require_POST
@login_required
def edit_customer(request, pk):
    customer = get_object_or_404(visible_customers(request.user), pk=pk)
    name = request.POST.get("name", "").strip()
    phone = request.POST.get("phone", "").strip()
    email = request.POST.get("email", "").strip()
    address = request.POST.get("address", "").strip()[:255]
    source = request.POST.get("source", "").strip()
    car_id = request.POST.get("interested_car", "").strip()
    car = Car.objects.filter(pk=car_id).first() if car_id else None

    error = None
    if not name or not phone:
        error = "Mijozning ismi va telefoni kiritilishi shart."
    elif len(normalize_phone(phone)) < 7:
        error = "Telefon raqamini to‘g‘ri kiriting."
    elif source and source not in Customer.Source.values:
        error = "Mijoz manbasini ro‘yxatdan tanlang."
    elif car_id and car is None:
        error = "Avtomobilni ro‘yxatdan tanlang."
    elif email:
        try:
            validate_email(email)
        except ValidationError:
            error = "Email manzil noto‘g‘ri."
    if error is None and find_duplicate(phone, exclude_pk=customer.pk) is not None:
        error = "Bu telefon raqami boshqa mijozda bor."
    if error:
        messages.error(request, error)
        return redirect("customer-detail", pk=customer.pk)

    customer.name = name[:150]
    customer.phone = phone[:30]
    customer.email = email
    customer.address = address
    customer.source = source
    customer.interested_car = car
    customer.save()
    log(request.user, f"Mijoz ma’lumotlari tahrirlandi: {customer.name}", customer)
    messages.success(request, "Mijoz ma’lumotlari saqlandi.")
    return redirect("customer-detail", pk=customer.pk)


@require_POST
@login_required
def add_note(request, pk):
    customer = get_object_or_404(visible_customers(request.user), pk=pk)
    text = request.POST.get("text", "").strip()
    if not text:
        messages.error(request, "Izoh matni bo‘sh bo‘lmasligi kerak.")
    elif len(text) > 2000:
        messages.error(request, "Izoh 2000 belgidan oshmasligi kerak.")
    else:
        Note.objects.create(customer=customer, author=request.user, text=text)
        messages.success(request, "Izoh qo‘shildi.")
    return redirect("customer-detail", pk=customer.pk)


def parse_due(value):
    try:
        due = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if timezone.is_naive(due):
        due = timezone.make_aware(due)
    return due


def task_fields(request):
    """Validated title, kind, due date and assignee from a task form, or None."""
    title = request.POST.get("title", "").strip()
    kind = request.POST.get("kind", "")
    due_at = parse_due(request.POST.get("due_at", ""))
    assignee = request.user
    if can_manage_all(request.user) and request.POST.get("assignee"):
        assignee = active_users().filter(pk=request.POST["assignee"]).first()
    if not title or len(title) > 200 or kind not in Task.Kind.values or not due_at or not assignee:
        messages.error(request, "Vazifa nomi, turi, muddati va mas’ul xodimni to‘g‘ri kiriting.")
        return None
    return title, kind, due_at, assignee


@require_POST
@login_required
def add_task(request, pk):
    customer = get_object_or_404(visible_customers(request.user), pk=pk)
    fields = task_fields(request)
    if fields:
        title, kind, due_at, assignee = fields
        Task.objects.create(
            customer=customer, assignee=assignee, kind=kind, title=title, due_at=due_at
        )
        log(request.user, f"Vazifa qo‘shildi: {title} ({user_label(assignee)})", customer)
        messages.success(request, "Vazifa qo‘shildi.")
    return redirect("customer-detail", pk=customer.pk)


@require_POST
@login_required
def edit_task(request, pk):
    task = get_object_or_404(visible_tasks(request.user), pk=pk)
    fields = task_fields(request)
    if fields:
        title, kind, due_at, assignee = fields
        if task.due_at != due_at or task.assignee_id != assignee.pk:
            task.reminder_sent_at = None
        task.title, task.kind, task.due_at, task.assignee = title, kind, due_at, assignee
        task.save()
        log(request.user, f"Vazifa tahrirlandi: {title}", task.customer)
        messages.success(request, "Vazifa saqlandi.")
    return redirect_back(request, customer_url(task.customer_id, "tasks"))


@require_POST
@login_required
def delete_task(request, pk):
    task = get_object_or_404(visible_tasks(request.user), pk=pk)
    customer = task.customer
    task.delete()
    log(request.user, f"Vazifa o‘chirildi: {task.title}", customer)
    messages.success(request, "Vazifa o‘chirildi.")
    return redirect_back(request, customer_url(customer.pk, "tasks"))


@require_POST
@login_required
def toggle_task(request, pk):
    task = get_object_or_404(visible_tasks(request.user), pk=pk)
    task.is_done = not task.is_done
    task.save(update_fields=["is_done"])
    messages.success(
        request,
        "Vazifa bajarildi deb belgilandi." if task.is_done else "Vazifa qayta ochildi.",
    )
    return redirect_back(request, reverse("dashboard") + "#tasks")


# --------------------------------------------------------------------------
# Inventory
# --------------------------------------------------------------------------

def parse_price(value):
    try:
        price = Decimal(value.strip())
    except (AttributeError, InvalidOperation):
        return None
    return price if price.is_finite() and price >= 0 else None


def clean_vin(value):
    """Upper-case VIN, '' when empty, or None when malformed."""
    vin = (value or "").strip().upper()
    if not vin:
        return ""
    if len(vin) != 17 or not vin.isalnum():
        return None
    return vin


def clean_year(value):
    value = (value or "").strip()
    if not value:
        return ""
    try:
        year = int(value)
    except ValueError:
        return None
    return year if 1990 <= year <= timezone.localdate().year + 1 else None


@require_POST
@login_required
def add_car(request):
    if not can_manage_all(request.user):
        raise PermissionDenied
    model_name = request.POST.get("model_name", "").strip()
    color = request.POST.get("color", "").strip()
    price = parse_price(request.POST.get("price", ""))
    status = request.POST.get("status", Car.Status.IN_STOCK)
    vin = clean_vin(request.POST.get("vin"))
    year = clean_year(request.POST.get("year"))
    trim = request.POST.get("trim", "").strip()[:100]
    if not model_name or not color or price is None or status not in Car.Status.values:
        messages.error(request, "Model, rang, narx va holatni to‘g‘ri kiriting.")
    elif vin is None or year is None:
        messages.error(request, "VIN 17 ta harf-raqamdan iborat bo‘lsin, yil esa 1990 dan katta.")
    else:
        try:
            Car.objects.create(
                model_name=model_name, color=color, price=price, status=status,
                vin=vin, year=year or None, trim=trim,
            )
        except IntegrityError:
            messages.error(request, f"VIN {vin} bilan avtomobil omborda allaqachon bor.")
        else:
            log(request.user, f"Omborga qo‘shildi: {model_name} — {color}")
            messages.success(request, f"{model_name} — {color} omborga qo‘shildi.")
    return redirect(reverse("dashboard") + "#inventory")


@require_POST
@login_required
def update_car(request, pk):
    if not can_manage_all(request.user):
        raise PermissionDenied
    car = get_object_or_404(Car, pk=pk)
    status = request.POST.get("status", "")
    price = parse_price(request.POST.get("price", ""))
    model_name = request.POST.get("model_name", car.model_name).strip()
    color = request.POST.get("color", car.color).strip()
    vin = clean_vin(request.POST.get("vin", car.vin))
    year = clean_year(request.POST.get("year", str(car.year or "")))
    trim = request.POST.get("trim", car.trim).strip()[:100]
    if status not in Car.Status.values or price is None or not model_name or not color:
        messages.error(request, "Holat va narxni to‘g‘ri kiriting.")
    elif vin is None or year is None:
        messages.error(request, "VIN 17 ta harf-raqamdan iborat bo‘lsin, yil esa 1990 dan katta.")
    else:
        old = f"{car} ({car.status}, {format_money(car.price)})"
        car.status, car.price = status, price
        car.model_name, car.color, car.vin, car.year, car.trim = (
            model_name[:100], color[:60], vin, year or None, trim
        )
        try:
            car.save()
        except IntegrityError:
            messages.error(request, f"VIN {vin} bilan boshqa avtomobil bor.")
        else:
            log(request.user, f"Avtomobil yangilandi: {old} → {car.status}, {format_money(car.price)}")
            messages.success(request, f"{car} yangilandi.")
    return redirect(reverse("dashboard") + "#inventory")


# --------------------------------------------------------------------------
# Audit log
# --------------------------------------------------------------------------

@require_GET
@login_required
def audit_log(request):
    if not can_manage_all(request.user):
        raise PermissionDenied
    entries = AuditLog.objects.select_related("user", "customer")
    user_id = request.GET.get("user", "")
    query = request.GET.get("q", "").strip()
    if user_id.isdigit():
        entries = entries.filter(user_id=user_id)
    if query:
        entries = entries.filter(Q(message__icontains=query) | Q(customer__name__icontains=query))
    context = base_context(request)
    context.update({
        "entries": Paginator(entries, 50).get_page(request.GET.get("page")),
        "users": get_user_model().objects.order_by("first_name", "username"),
        "selected_user": user_id,
        "query": query,
    })
    return render(request, "crm/audit_log.html", context)


# --------------------------------------------------------------------------
# Profile, password and Telegram
# --------------------------------------------------------------------------

def profile_context(request, password_form=None):
    profile, _ = StaffProfile.objects.get_or_create(user=request.user)
    context = base_context(request)
    context.update({
        "profile": profile,
        "password_form": password_form or PasswordChangeForm(request.user),
        "telegram_ready": telegram.is_configured() and bool(settings.TELEGRAM_BOT_USERNAME),
        "telegram_link": telegram.link_url(profile.telegram_link_token)
        if profile.telegram_link_token else "",
    })
    return context


@require_http_methods(["GET", "POST"])
@login_required
def profile(request):
    if request.method == "POST":
        user = request.user
        email = request.POST.get("email", "").strip()
        try:
            if email:
                validate_email(email)
        except ValidationError:
            messages.error(request, "Email manzil noto‘g‘ri.")
        else:
            user.first_name = request.POST.get("first_name", "").strip()[:150]
            user.last_name = request.POST.get("last_name", "").strip()[:150]
            user.email = email
            user.save(update_fields=["first_name", "last_name", "email"])
            messages.success(request, "Profil saqlandi.")
        return redirect("profile")
    return render(request, "crm/profile.html", profile_context(request))


@require_POST
@login_required
def change_password(request):
    form = PasswordChangeForm(request.user, request.POST)
    if form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        log(user, "Parol o‘zgartirildi")
        messages.success(request, "Parol o‘zgartirildi.")
        return redirect("profile")
    messages.error(request, "Parol o‘zgarmadi: xatolarni tuzating.")
    return render(request, "crm/profile.html", profile_context(request, form))


@require_POST
@login_required
def telegram_link(request):
    profile, _ = StaffProfile.objects.get_or_create(user=request.user)
    if request.POST.get("action") == "unlink":
        profile.telegram_chat_id = ""
        profile.telegram_link_token = ""
        profile.save(update_fields=["telegram_chat_id", "telegram_link_token"])
        messages.success(request, "Telegram uzildi.")
    elif telegram.is_configured():
        profile.new_telegram_token()
        messages.success(
            request,
            "Quyidagi tugmani bosing va botda “Start”ni bosing. "
            "Ulanish 2 daqiqa ichida tasdiqlanadi.",
        )
    return redirect("profile")


RESET_THROTTLE_SECONDS = 120


@require_http_methods(["GET", "POST"])
def password_reset_request(request):
    """Send a reset link by Telegram or e-mail without revealing who exists."""
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        user = get_user_model().objects.filter(
            Q(username__iexact=username) | Q(email__iexact=username), is_active=True
        ).first() if username else None
        if user is not None and cache.add(f"pwreset:{user.pk}", 1, RESET_THROTTLE_SECONDS):
            link = request.build_absolute_uri(
                reverse(
                    "password_reset_confirm",
                    args=[urlsafe_base64_encode(force_bytes(user.pk)),
                          default_token_generator.make_token(user)],
                )
            )
            text = (
                "Toyota CRM: parolni tiklash havolasi (1 soat amal qiladi):\n"
                f"{link}\n\nAgar siz so‘ramagan bo‘lsangiz, bu xabarni e’tiborsiz qoldiring."
            )
            chat_id = getattr(getattr(user, "staff_profile", None), "telegram_chat_id", "")
            sent = telegram.send_message(chat_id, text) if chat_id else False
            if not sent and user.email:
                send_mail("Toyota CRM: parolni tiklash", text, None, [user.email],
                          fail_silently=True)
        return render(request, "crm/password_reset_sent.html")
    return render(request, "crm/password_reset_request.html")


# --------------------------------------------------------------------------
# Excel export
# --------------------------------------------------------------------------

def write_sheet(sheet, headers, rows):
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="EB0A1E")
    for row in rows:
        sheet.append(row)
    for column in sheet.columns:
        width = max(len(str(cell.value or "")) for cell in column)
        sheet.column_dimensions[column[0].column_letter].width = min(max(width + 2, 10), 50)
    sheet.freeze_panes = "A2"


@require_GET
@login_required
def export_excel(request):
    deals = list(visible_deals(request.user).prefetch_related("payments").order_by("pk"))
    for deal in deals:
        deal._paid_total = sum((p.amount for p in deal.payments.all()), Decimal("0"))
    workbook = Workbook()
    deals_sheet = workbook.active
    deals_sheet.title = "Bitimlar"
    write_sheet(
        deals_sheet,
        ["№", "Mijoz", "Telefon", "Avtomobil", "Bosqich", "Menejer", "Summa (so‘m)",
         "To‘langan (so‘m)", "Qoldiq (so‘m)", "To‘lov turi", "Manba", "Yo‘qotish sababi", "Sana"],
        [
            [
                deal.pk,
                deal.customer.name,
                deal.customer.phone,
                str(deal.display_car or ""),
                deal.get_stage_display(),
                deal.manager.get_full_name() or deal.manager.username,
                float(deal.total_price),
                float(deal.paid_total),
                float(deal.remaining),
                deal.get_payment_type_display(),
                deal.customer.get_source_display(),
                deal.get_lost_reason_display() if deal.lost_reason else "",
                timezone.localtime(deal.created_at).strftime("%d.%m.%Y %H:%M"),
            ]
            for deal in deals
        ],
    )
    write_sheet(
        workbook.create_sheet("Mijozlar"),
        ["№", "Mijoz", "Telefon", "Email", "Manzil", "Manba", "Qiziqqan avtomobil",
         "Qo‘shilgan sana"],
        [
            [
                customer.pk,
                customer.name,
                customer.phone,
                customer.email,
                customer.address,
                customer.get_source_display(),
                str(customer.interested_car or ""),
                timezone.localtime(customer.created_at).strftime("%d.%m.%Y %H:%M"),
            ]
            for customer in visible_customers(request.user).order_by("pk")
        ],
    )
    write_sheet(
        workbook.create_sheet("To‘lovlar"),
        ["Bitim №", "Mijoz", "Sana", "Summa (so‘m)", "Usul", "Izoh"],
        [
            [
                deal.pk,
                deal.customer.name,
                payment.paid_at.strftime("%d.%m.%Y"),
                float(payment.amount),
                payment.get_method_display(),
                payment.comment,
            ]
            for deal in deals
            for payment in deal.payments.all()
        ],
    )
    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="toyota-crm-{timezone.localdate():%Y-%m-%d}.xlsx"'
    )
    return response


# --------------------------------------------------------------------------
# CSRF failures
# --------------------------------------------------------------------------

def csrf_failure(request, reason=""):
    """Handle a form posted with an outdated CSRF token.

    Signing in rotates the CSRF token, so a second click on "Kirish", the
    Back button or another open login tab posts a stale token. For the login
    form this is harmless: send a signed-in user to the CRM and anyone else
    back to a fresh login form instead of a bare 403 page. Every other form
    keeps Django's normal 403 response.
    """
    if request.method == "POST" and request.path == reverse("login"):
        if request.user.is_authenticated:
            return redirect(settings.LOGIN_REDIRECT_URL)
        return redirect(f"{reverse('login')}?expired=1")
    from django.views.csrf import csrf_failure as default_csrf_failure

    return default_csrf_failure(request, reason=reason)
