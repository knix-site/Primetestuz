# PRIME TEST uchun Rasch imtihonlari

Bu qo‘shimcha knix-site/Primetestuz loyihasining main tarmog‘idan olingan kod bilan mahalliy muhitda tekshirildi. Mustaqil bot emas. main.py, rasch_test.py, rasch_web.py, shablonlar va oddiy testlar o‘z joyida qoladi. Alohida ishga tushiruvchi modul Telegram menyusi va Flask javoblarini ishlash vaqtida ulaydi. SQLite bazasiga pm_exam va pm_jobs jadvallari va uchta himoya triggeri qo‘shiladi.

## Render orqali ulash

1. Avval ishlayotgan bazaning zaxira nusxasini oling. Agar amaldagi token GitHub’da ko‘ringan bo‘lsa, BotFather orqali uni bekor qiling. Yangi tokenni kodga va GitHub’ga joylamang. Ochiq koddagi eski maxfiy qiymatlarni ham olib tashlash tavsiya qilinadi.
2. ZIPni oching. prime_mock.py, mock_pdf.py va requirements-mock.txt fayllarini GitHub’da main.py turgan joyga qo‘shing. Loyiha ichidagi DejaVuSans.ttf va dejavu-sans-bold.ttf kerak. Namunalar va check_mock.py serverda shart emas.
3. Render → Primetest → Environment ichida BOT_TOKEN, SUPER_ADMIN_ID (sizning raqamli Telegram ID), BASE_SITE_URL (https://primetest.onrender.com, oxirida / belgisisiz) va DB_PATH ni tekshiring. Bot va sayt ayni bazada ishlashi kerak. Bazani ko‘chirayotganda yangi yo‘lga ishlayotgan bazaning nusxasini joylang. Bo‘sh yangi yo‘l eski ma’lumotlarni avtomatik ko‘chirmaydi.
4. Render → Settings → Build Command maydoniga quyidagi buyruqni yozing.

       pip install -r requirements-mock.txt

5. Start Command maydoniga quyidagini yozing.

       python prime_mock.py

6. Deploy qiling. Bu buyruq bitta jarayonda sayt va botni ishga tushiradi. Shu token bilan boshqa polling jarayoni ishlamasin. Bir nusxada ishlating. Eski gunicorn web:app bu qo‘shimchani yuklamaydi.
7. Render Free uyquga ketsa Telegram polling ham to‘xtaydi. Saytga so‘rov xizmatni uyg‘otishi mumkin. Vaqt serverda hisoblanadi. Uzluksiz imtihon uchun doim ishlaydigan xizmat va doimiy disk ishlating. Vaqtinchalik diskda qayta joylash yoki qayta ishga tushish ma’lumotlarni yo‘qotishi mumkin.

## Imtihon

1. Shaxsiy chatda /admin → 🎯 Rasch test yaratish orqali 35 ta tanlovli va 20 ta yozma band kalitini kiriting. Kalitni tekshiring. Hozircha kodni bermang.
2. /mock yoki /admin → 🏆 Rasch imtihonlari orqali yangi testni tanlang. Javob topshirilgan eski testni bu rejimga o‘tkazib bo‘lmaydi.
3. Geometriya savollarini belgilang. Qolganlari algebra bo‘ladi. 36–45 ning A va B qismlari bir bo‘limga kiradi, har biri mustaqil baholanadi. Usulni tanlang va ▶ Testni ochish tugmasini bosing. Shu paytdan 3 soat boshlanadi. Kalit va test o‘chirishdan himoyalanadi.
4. Kodni tarqating. O‘quvchi botga /start yuboradi, ro‘yxatdan o‘tadi va 🎯 Rasch test orqali kodni kiritadi. Faqat yakuniy topshirilgan javoblar hisobga olinadi. Qoralama hisoblanmaydi. Bo‘sh band 0 oladi.
5. 3 soat o‘tgach qabul yopiladi. /mock → test → 🏁 Testni yakunlash ni imtihonni ochgan admin bosadi. Erta yoki takroriy yakunlash rad etiladi. Hisobot avval egasiga, keyin har bir qatnashchiga shaxsiy xabar va PDF yuboriladi. QR kod raqam va ballni saqlaydi. Onlayn tasdiqlash xizmati yo‘q.
6. Yangilash orqali navbatni ko‘ring. Vaqtinchalik xatolarda qayta urinish bor. Botni bloklagan foydalanuvchi blokdan chiqargach, Xatolarni qayta yuborish tugmasini bosing. Muvaffaqiyatli yuborilganlar qayta navbatga olinmaydi. Telegram qabul qilgan zahoti jarayon uzilib qolsa, oxirgi xabar takrorlanishi mumkin. Baza shaxsiy ma’lumot saqlaydi, uni ommaga joylamang.

## Hisoblash

- Vaznli rejim standart tanlov. N kishi topshirgan, k kishi bandni to‘g‘ri topgan bo‘lsa, vazn 1 + (N − k + 0.5)/(N + 1). Barcha 55 vazn yig‘indisi 75 ga moslanadi. To‘g‘ri yechilgan bandlar ballari qo‘shiladi. Vaznlar yaxlitlanmasdan hisoblanadi. Bu mualliflik sinov usuli.
- Rasch 1PL mavjud estimate_difficulties va _theta_for_raw funksiyalarini ishlatadi. Bir xil testda teng xom natija teng ball beradi. 50 + 12.5 × theta standart shkala, 0–75 oralig‘ida. Barchasi xato bo‘lsa 0, hammasi to‘g‘ri bo‘lsa 75. Bo‘limlar ulushi to‘g‘ri javob soniga mutanosib. Kichik guruhda baho beqaror.
- A+ 70 dan, A 65 dan, B+ 60 dan, B 55 dan, C+ 50 dan, C 46 dan boshlanadi. Pastroq natijaga ham PDF beriladi. Teng ballarga teng o‘rin. Foiz koeffitsiyenti p = min(ball / 65, 1). 46 dan boshlab DTM ustunlari 11 + 93p va 11 + 63p, undan pastda 0. Bular namuna asosidagi taxminlar. UZBMB rasmiy bahosi emas. Eski Excel va kalibrlash menyusi o‘z shkalasini ishlatadi. Imtihon uchun /mock hisobotidan foydalaning.

## Mahalliy tekshiruv

Loyiha nusxasida bog‘liqliklarni o‘rnatib python check_mock.py buyrug‘ini bajaring. Vaqtinchalik baza, soxta bot va 83 ta sun’iy profil ishlatiladi. Namuna PDF va matn shu katalogda qayta yaratiladi. Haqiqiy Telegramga hech narsa ketmaydi. Yangilanishdan keyin ham tekshiruvni takrorlang, chunki modul mavjud loyiha funksiyalari va shabloniga bog‘langan.
