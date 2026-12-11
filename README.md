# Toyota CRM

Toyota avtosaloni uchun mijozlar va sotuvlarni boshqarish tizimi (CRM).
Django 5.2 asosida yozilgan o'quv loyihasi, Oracle Cloud'da ishlaydi.

Jonli tizim: https://husanprogrammer.uz

## Imkoniyatlar

- **Mijozlar va lidlar** — yangi mijoz qiziqqan avtomobili, bitim summasi va
  qayerdan kelgani (Instagram, sayt, tavsiya…) bilan "Yangi Lid" bitimi
  sifatida qo'shiladi. Bir telefon raqami ikki marta kiritilmaydi (formatidan
  qat'i nazar); mavjud mijozga yangi bitim kartochkadan ochiladi.
- **Sotuv voronkasi (Kanban)** — Yangi Lid → Muloqot qilindi → Test-Drayv →
  Shartnoma → Sotildi; sotib olmagan mijoz sababi bilan "Yo'qotildi" deb
  belgilanadi va keyin qayta ochilishi mumkin. Har bir bosqich o'zgarishi
  (kim, qachon) tarixda saqlanadi.
- **Avtomobil band qilish** — bitim "Shartnoma"ga o'tganda uning avtomobili
  avtomatik "Band qilingan", "Sotildi"da "Sotilgan" bo'ladi, orqaga qaytsa
  omborga qaytadi; bitta avtomobil ikki bitimga biriktirilmaydi.
- **Mijoz kartochkasi** — mijoz ma'lumotlarini tahrirlash, bitimlar (summa,
  avtomobil, to'lov turi, menejer), to'lovlar, hujjatlar, muloqot tarixi va
  vazifalar bitta sahifada.
- **To'lovlar** — avans, karta, bank o'tkazmasi, kredit, trade-in; to'langan
  va qolgan summa, ortiqcha to'lov qabul qilinmaydi.
- **Hujjatlar** — invoice va oldi-sotdi shartnomasi PDF; pasport nusxasi va
  boshqa fayllarni yuklash (PDF/JPG/PNG/Word, 8 MB gacha).
- **Vazifalar** — qo'ng'iroq, test-drayv, uchrashuv; tahrirlash, o'chirish,
  oylik kalendar; muddati o'tganlari ajratib ko'rsatiladi.
- **Telegram bot** — vazifa muddatidan 1 soat oldin eslatma, parolni tiklash
  havolasi, sayt ishlamay qolsa administratorga xabar.
- **Qidiruv** — mijozni ism yoki telefon (istalgan formatda) bo'yicha topish;
  mijozlar ro'yxati sahifalarga bo'lingan.
- **Excel eksport** — bitimlar, mijozlar va to'lovlar `.xlsx` faylga.
- **Avtomobillar ombori** — model, komplektatsiya, yil, rang, VIN, narx,
  holat; direktor va administrator tahrirlaydi.
- **Direktor KPI** — davr filtri (shu oy, o'tgan oy, shu yil, barcha vaqt),
  oylik reja va bajarilishi, lid manbalari, yo'qotish sabablari, modellar va
  xodimlar bo'yicha sotuvlar, konversiya.
- **Amallar jurnali** — kim nimani o'zgartirganini direktor va administrator
  ko'radi.
- **Profil** — ism, email, parolni o'zgartirish, Telegram'ni ulash;
  login sahifasida "Parolni unutdingizmi?".
- **Rollar**:
  - *Xodim* — faqat o'z mijozlari, bitimlari va vazifalari bilan ishlaydi;
  - *Direktor* — hamma bitimlarni ko'radi, lidlarni taqsimlaydi, KPI;
  - *Administrator* — `/admin/` panelida foydalanuvchi va rollarni boshqaradi.

## Texnologiyalar

| Qism | Texnologiya |
| --- | --- |
| Backend | Python 3.12, Django 5.2 |
| Baza | SQLite (lokal), PostgreSQL (production) |
| Hujjatlar | ReportLab (PDF), openpyxl (Excel) |
| Server | nginx, Gunicorn, WhiteNoise |
| Bulut | Oracle Cloud Always Free: Compute, VCN, Object Storage |

## Lokal ishga tushirish

```powershell
git clone https://github.com/xusan223/tayota_crm.git
cd tayota_crm

python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

python manage.py migrate
python manage.py createsuperuser
python manage.py seed_demo_data   # ixtiyoriy: 100 ta namunaviy mijoz
python manage.py runserver
```

So'ng http://127.0.0.1:8000/ (CRM) va http://127.0.0.1:8000/admin/ ni oching.
Superuser avtomatik *Administrator* rolini oladi; boshqa foydalanuvchilarga
admin panelning "Xodim rollari" bo'limida rol bering.

## Testlar

```powershell
python manage.py test
```

## Loyiha tuzilishi

```
tayota_crm/            Django sozlamalari, URL'lar, /health/ endpoint
crm/
  models.py            Car, Customer, Deal, Note, Task, Document, StaffProfile
  views.py             Sahifalar va rollarga qarab ruxsatlar
  invoices.py          Invoice PDF yaratish
  signals.py           Yangi foydalanuvchiga avtomatik rol berish
  templates/, static/  Interfeys (HTML, CSS, JS)
  tests.py, tests_features.py
deploy/oracle/         Server sozlash, HTTPS, zaxira va yangilash skriptlari
```

## Muhit o'zgaruvchilari (production)

| O'zgaruvchi | Vazifasi |
| --- | --- |
| `DJANGO_SECRET_KEY` | Maxfiy kalit (production'da majburiy) |
| `DATABASE_URL` | PostgreSQL manzili |
| `DJANGO_DEBUG` | `False` production uchun |
| `DJANGO_ALLOWED_HOSTS` | Ruxsat etilgan domenlar, vergul bilan |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | CSRF uchun ishonchli manzillar |
| `DJANGO_SERVE_HTTPS` | HTTPS yo'q bo'lsa `False` (aks holda login ishlamaydi) |
| `DJANGO_SECURE_SSL_REDIRECT` | HTTP'ni HTTPS'ga yo'naltirish |
| `DJANGO_MEDIA_ROOT` | Invoice fayllari papkasi |
| `DJANGO_S3_DOCUMENTS_BUCKET` | Ixtiyoriy: hujjatlarni S3 bucket'da saqlash |

`DJANGO_DEBUG` o'rnatilmagan bo'lsa loyiha lokal rejimda (SQLite, DEBUG=True)
ishlaydi.

## Deploy

Oracle Cloud'ga joylashtirish va yangilash: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Hujjatlar

Texnik topshiriq, kurs loyihasi hisoboti (Word va PDF) va skrinshotlar: [docs/](docs/).
