from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from crm import telegram
from crm.models import StaffProfile, Task

REMIND_BEFORE = timedelta(hours=1)
# Tasks that were overdue for longer than this when the bot first saw them
# are not reminded about (for example right after the bot is switched on).
STALE_AFTER = timedelta(hours=12)


class Command(BaseCommand):
    help = (
        "Telegram bot: xodimlarning Telegram'ini ulaydi va vazifa muddatidan "
        "1 soat oldin eslatma yuboradi. Taymer har 2 daqiqada ishga tushiradi."
    )

    def handle(self, *args, **options):
        if not telegram.is_configured():
            self.stdout.write("TELEGRAM_BOT_TOKEN sozlanmagan, hech narsa qilinmadi.")
            return
        linked = self.link_accounts()
        sent = self.send_reminders()
        if options["verbosity"] >= 1 and (linked or sent):
            self.stdout.write(f"Ulangan: {linked}, eslatmalar: {sent}")

    def link_accounts(self):
        updates = telegram.get_updates()
        linked = 0
        for update in updates:
            message = update.get("message") or {}
            chat_id = str((message.get("chat") or {}).get("id") or "")
            text = (message.get("text") or "").strip()
            if not chat_id or not text.startswith("/start"):
                continue
            token = text.removeprefix("/start").strip()
            profile = (
                StaffProfile.objects.select_related("user")
                .filter(telegram_link_token=token)
                .first()
                if token
                else None
            )
            if profile is None:
                telegram.send_message(
                    chat_id,
                    "Bu bot Toyota CRM xodimlari uchun. Ulash uchun CRM'dagi "
                    "“Profil” sahifasida “Telegram'ni ulash” tugmasini bosing.",
                )
                continue
            profile.telegram_chat_id = chat_id
            profile.telegram_link_token = ""
            profile.save(update_fields=["telegram_chat_id", "telegram_link_token"])
            name = profile.user.get_full_name() or profile.user.username
            telegram.send_message(
                chat_id,
                f"✅ {name}, Telegram Toyota CRM'ga ulandi. Vazifalar muddatidan "
                "1 soat oldin shu yerga eslatma keladi.",
            )
            linked += 1
        if updates:
            # Confirm the processed updates so they are not returned again.
            telegram.get_updates(offset=updates[-1]["update_id"] + 1)
        return linked

    def send_reminders(self):
        now = timezone.now()
        tasks = (
            Task.objects.filter(
                is_done=False,
                reminder_sent_at__isnull=True,
                due_at__lte=now + REMIND_BEFORE,
                due_at__gte=now - STALE_AFTER,
            )
            .exclude(assignee__staff_profile__telegram_chat_id="")
            .select_related("customer", "assignee__staff_profile")
        )
        sent = 0
        for task in tasks:
            due = timezone.localtime(task.due_at)
            overdue = " (muddati o‘tdi!)" if task.due_at < now else ""
            text = (
                f"⏰ Eslatma: {task.title}\n"
                f"Turi: {task.get_kind_display()}\n"
                f"Mijoz: {task.customer.name}, {task.customer.phone}\n"
                f"Muddat: {due:%d.%m.%Y %H:%M}{overdue}"
            )
            if telegram.send_message(task.assignee.staff_profile.telegram_chat_id, text):
                task.reminder_sent_at = now
                task.save(update_fields=["reminder_sent_at"])
                sent += 1
        return sent
