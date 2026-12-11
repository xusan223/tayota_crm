"""Business rules shared by the views: stage changes, car reservation, audit log."""

from django.db import transaction
from django.utils import timezone

from .models import AuditLog, Car, Deal, DealStageChange


class DealError(Exception):
    """A change the rules do not allow; the message is shown to the user."""


def user_label(user):
    if user is None:
        return "—"
    return user.get_full_name() or user.username


def log(user, message, customer=None):
    AuditLog.objects.create(user=user, message=message[:300], customer=customer)


def car_holder(car, exclude_deal=None):
    """The deal (other than ``exclude_deal``) that has reserved or bought ``car``."""
    deals = Deal.objects.filter(car=car, stage__in=Deal.CAR_HOLDING_STAGES)
    if exclude_deal is not None:
        deals = deals.exclude(pk=exclude_deal.pk)
    return deals.select_related("customer").first()


def check_car_available(deal, car):
    holder = car_holder(car, exclude_deal=deal)
    if holder is not None:
        raise DealError(
            f"{car} allaqachon “{holder.customer.name}” bitimiga "
            f"({holder.get_stage_display()}) biriktirilgan. Boshqa avtomobil tanlang."
        )
    if car.status == Car.Status.SOLD:
        raise DealError(f"{car} sotilgan. Bitimga boshqa avtomobil tanlang.")


def hold_car(deal):
    """Mark the deal's car reserved or sold to match the deal's stage."""
    car = deal.car
    if car is None:
        return
    status = Car.Status.SOLD if deal.stage == Deal.Stage.SOLD else Car.Status.RESERVED
    if car.status != status:
        car.status = status
        car.save(update_fields=["status"])


def release_car(car, deal):
    """Put ``car`` back in stock unless another deal still holds it."""
    if car is None or car_holder(car, exclude_deal=deal) is not None:
        return
    if car.status != Car.Status.IN_STOCK:
        car.status = Car.Status.IN_STOCK
        car.save(update_fields=["status"])


@transaction.atomic
def change_stage(deal, stage, user, lost_reason="", lost_comment=""):
    """Move ``deal`` to ``stage``, keeping its car, history and dates in step."""
    if stage not in Deal.Stage.values:
        raise DealError("Bunday bosqich mavjud emas.")
    old_stage = deal.stage
    if stage == old_stage:
        return False
    if stage == Deal.Stage.LOST and lost_reason not in Deal.LostReason.values:
        raise DealError("Bitim nima sababdan yo‘qotilganini tanlang.")

    holding = stage in Deal.CAR_HOLDING_STAGES
    was_holding = old_stage in Deal.CAR_HOLDING_STAGES
    if holding and not was_holding and deal.car is not None:
        check_car_available(deal, deal.car)

    deal.stage = stage
    if stage in Deal.CLOSED_STAGES:
        deal.closed_at = timezone.now()
    else:
        deal.closed_at = None
    if stage == Deal.Stage.LOST:
        deal.lost_reason = lost_reason
        deal.lost_comment = lost_comment.strip()[:255]
    else:
        deal.lost_reason = ""
        deal.lost_comment = ""
    deal.save(update_fields=["stage", "closed_at", "lost_reason", "lost_comment"])

    if holding:
        hold_car(deal)
    elif was_holding:
        release_car(deal.car, deal)

    DealStageChange.objects.create(
        deal=deal, from_stage=old_stage, to_stage=stage, changed_by=user
    )
    message = f"Bitim #{deal.pk} ({deal.customer.name}): {old_stage} → {stage}"
    if stage == Deal.Stage.LOST:
        message += f" — {deal.get_lost_reason_display()}"
    log(user, message, deal.customer)
    return True


def stage_before_lost(deal):
    change = deal.stage_changes.filter(to_stage=Deal.Stage.LOST).first()
    if change and change.from_stage in Deal.PIPELINE:
        return change.from_stage
    return Deal.Stage.CONTACTED


@transaction.atomic
def change_car(deal, car, user):
    """Point the deal at another car (or none), moving any reservation along."""
    old_car = deal.car
    if old_car == car:
        return False
    holding = deal.stage in Deal.CAR_HOLDING_STAGES
    if holding and car is not None:
        check_car_available(deal, car)
    deal.car = car
    deal.save(update_fields=["car"])
    if holding:
        release_car(old_car, deal)
        hold_car(deal)
    log(
        user,
        f"Bitim #{deal.pk} avtomobili: {old_car or '—'} → {car or '—'}",
        deal.customer,
    )
    return True


def record_new_deal(deal, user):
    DealStageChange.objects.create(
        deal=deal, from_stage="", to_stage=deal.stage, changed_by=user
    )
    log(
        user,
        f"Yangi bitim #{deal.pk}: {deal.customer.name}, {deal.total_price:,.0f} so‘m, "
        f"menejer {user_label(deal.manager)}".replace(",", " "),
        deal.customer,
    )
