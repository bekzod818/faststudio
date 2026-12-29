"""Uzbek (Latin script) messages (ADR-0025 §4).

Ids, placeholders and plural categories (one, other) match `en.py`. The
letters oʻ and gʻ use U+02BB and the tutuq belgisi uses U+02BC, as the
official Latin alphabet does. Uzbek nouns after a number stay singular, so
both plural forms are usually the same.
"""

from __future__ import annotations

MESSAGES: dict[str, str | dict[str, str]] = {
    "error.invalid_query": "Notoʻgʻri soʻrov.",
    "error.not_authenticated": "Tizimga kirish talab qilinadi.",
    "error.invalid_credentials": "Foydalanuvchi nomi yoki parol notoʻgʻri.",
    "error.csrf_failed": "Soʻrov CSRF tekshiruvidan oʻtmadi.",
    "error.forbidden": "Ruxsat yoʻq.",
    "error.out_of_scope": "Bu oʻzgarishdan keyin yozuvni koʻra olmay qolasiz.",
    "error.action_refused": "Amal rad etildi.",
    "error.not_found": "Topilmadi.",
    "error.method_not_allowed": "Bu usulga ruxsat berilmagan.",
    "error.conflict": "Ziddiyat.",
    "error.self_lockout": "Oʻz kirish huquqingizni olib tashlay olmaysiz.",
    "error.last_admin": "Kamida bitta faol administrator qolishi kerak.",
    "error.protected_account": "Bu hisob himoyalangan, uni bu yerda oʻzgartirib boʻlmaydi.",
    "error.validation_error": "Notoʻgʻri maʼlumot.",
    "error.payload_too_large": "Soʻrov hajmi juda katta.",
    "error.rate_limited": "Soʻrovlar juda koʻp.",
    "error.export_too_large": (
        "Eksport uchun qatorlar juda koʻp; roʻyxatni qidiruv yoki filtrlar bilan toraytiring."
    ),
    "error.internal_error": "Serverning ichki xatosi.",
    "error.service_unavailable": "Kerakli xizmat ishlamayapti. Birozdan soʻng qayta urining.",
    "error.storage_full": "Fayllar omborida joy qolmadi.",
    "error.cross_origin": "Boshqa manbadan kelgan soʻrov rad etildi.",
    "error.still_referenced": "Bu yozuvga hali boshqa yozuvlar bogʻlangan.",
    "error.upload_running": "Sizning yuklashingiz hali tugamagan.",
    "error.file_too_large": {
        "one": "Fayl hajmi koʻpi bilan {count} bayt boʻlishi kerak.",
        "other": "Fayl hajmi koʻpi bilan {count} bayt boʻlishi kerak.",
    },
    "issue.body_not_json": "Soʻrov tanasi JSON boʻlishi kerak.",
    "issue.invalid_value": "Notoʻgʻri qiymat.",
    "issue.upload_invalid": "Yuklangan fayl yaroqsiz yoki muddati oʻtgan; faylni qayta yuklang.",
    "issue.upload_in_use": "Bu fayl allaqachon yozuvda ishlatilgan; faylni qayta yuklang.",
    "issue.foreign_key": "Bogʻlangan yozuv mavjud emas.",
    "issue.links_truncated": {
        "one": "Bogʻlanishlar {count} tadan koʻp; bu maydonni bu yerda tahrirlab boʻlmaydi.",
        "other": "Bogʻlanishlar {count} tadan koʻp; bu maydonni bu yerda tahrirlab boʻlmaydi.",
    },
    "issue.database_rejected": "Maʼlumotlar bazasi qiymatni rad etdi.",
    "issue.filename_header": (
        "Fayl nomini X-FastStudio-Filename sarlavhasida yuboring (UTF-8, foiz bilan kodlangan)."
    ),
    "issue.file_empty": "Fayl boʻsh.",
    "issue.not_an_image": "Fayl PNG, JPEG, GIF yoki WebP rasmi emas.",
    "issue.image_type_refused": "Bu turdagi rasm bu yerda qabul qilinmaydi.",
    "issue.file_type_refused": "Bu turdagi fayl bu yerda qabul qilinmaydi.",
    "issue.file_content_mismatch": "Fayl mazmuni uning kengaytmasiga mos kelmaydi.",
    "issue.too_many_keys": {
        "one": "Bitta amalda koʻpi bilan {count} ta yozuv.",
        "other": "Bitta amalda koʻpi bilan {count} ta yozuv.",
    },
    "issue.invalid_key": "Yaroqsiz kalit.",
    "issue.duplicate_selection": "Har bir yozuvni faqat bir marta tanlash mumkin.",
    "issue.value_error": "Qiymat xatosi: {error}",
    "issue.no_nul": "NUL belgilari boʻlmasligi kerak",
    "issue.uuid_format": "8-4-4-4-12 koʻrinishidagi oʻn oltilik UUID boʻlishi kerak",
    "issue.json_finite": "JSON sonlari chekli boʻlishi kerak",
    "issue.json_safe_integer": (
        "JSON butun sonlari ±(2**53 - 1) oraligʻida boʻlishi kerak; "
        "kattaroq sonlarni satr sifatida yuboring"
    ),
    "issue.naive_datetime": "bu maydon mahalliy vaqtni vaqt mintaqasisiz saqlaydi",
    "issue.datetime_range": "sana va vaqt UTC boʻyicha ruxsat etilgan oraliqdan tashqarida",
    "issue.duplicate_keys": "takrorlangan kalitlar boʻlmasligi kerak",
    "issue.decimal_fit": (
        "ustunga aniq sigʻishi kerak: oʻnli ajratgichdan oldin yoki keyin raqamlar juda koʻp"
    ),
    "pydantic.missing": "Majburiy maydon",
    "pydantic.extra_forbidden": "Qoʻshimcha maydonlarga ruxsat berilmaydi",
    "pydantic.string_too_short": {
        "one": "Satr kamida {count} ta belgidan iborat boʻlishi kerak",
        "other": "Satr kamida {count} ta belgidan iborat boʻlishi kerak",
    },
    "pydantic.string_too_long": {
        "one": "Satr koʻpi bilan {count} ta belgidan iborat boʻlishi kerak",
        "other": "Satr koʻpi bilan {count} ta belgidan iborat boʻlishi kerak",
    },
    "pydantic.string_type": "Qiymat satr boʻlishi kerak",
    "pydantic.int_parsing": "Qiymat butun son boʻlishi kerak",
    "pydantic.float_parsing": "Qiymat son boʻlishi kerak",
    "pydantic.decimal_parsing": "Qiymat oʻnli son boʻlishi kerak",
    "pydantic.bool_parsing": "Qiymat mantiqiy (ha yoki yoʻq) boʻlishi kerak",
    "pydantic.date_parsing": "Qiymat YYYY-OO-KK koʻrinishidagi sana boʻlishi kerak",
    "pydantic.datetime_parsing": "Qiymat sana va vaqt boʻlishi kerak",
    "pydantic.greater_than_equal": "Qiymat kamida {ge} boʻlishi kerak",
    "pydantic.less_than_equal": "Qiymat koʻpi bilan {le} boʻlishi kerak",
    "pydantic.enum": "Ruxsat etilgan qiymatlar: {expected}",
    "pydantic.literal_error": "Ruxsat etilgan qiymatlar: {expected}",
    "action.delete_selected.label": "Tanlanganlarni oʻchirish",
    "action.delete_selected.confirm": (
        "Tanlangan yozuvlar oʻchirilsinmi? Buni ortga qaytarib boʻlmaydi."
    ),
    "action.delete_selected.result": {
        "one": "Oʻchirildi: {count}",
        "other": "Oʻchirildi: {count}",
    },
    "dashboard.none": "(yoʻq)",
    "dashboard.other": "Boshqalar",
    "dashboard.count": "Soni",
    "dashboard.yes": "Ha",
    "dashboard.no": "Yoʻq",
    "export.label_column": "{label} (nomi)",
    "error.export_rows": {
        "one": (
            "Koʻpi bilan {limit} ta qatorni eksport qilish mumkin; "
            "roʻyxatni qidiruv yoki filtrlar bilan toraytiring."
        ),
        "other": (
            "Koʻpi bilan {limit} ta qatorni eksport qilish mumkin; "
            "roʻyxatni qidiruv yoki filtrlar bilan toraytiring."
        ),
    },
    "error.export_running": "Sizning eksportingiz hali bajarilmoqda.",
    "issue.excel_extra": "Excel eksporti uchun faststudio[excel] qoʻshimcha paketi kerak.",
    "password.empty": "Parolni kiriting.",
    "password.max_length": {
        "one": "Koʻpi bilan {count} ta belgi ishlating.",
        "other": "Koʻpi bilan {count} ta belgi ishlating.",
    },
    "password.nul": "NUL belgisini olib tashlang.",
    "password.min_length": {
        "one": "Kamida {count} ta belgi ishlating.",
        "other": "Kamida {count} ta belgi ishlating.",
    },
    "password.numeric": "Faqat raqamlardan iborat parol ishlatmang.",
    "password.similar": "Parol hisob nomi yoki e-pochtasiga juda oʻxshash.",
    "password.common": "Bu parol juda keng tarqalgan.",
    "issue.current_incorrect": "Joriy parol notoʻgʻri.",
    "issue.password_reused": "Bu yerda avval ishlatmagan parolingizni tanlang.",
    "error.set_own": "Oʻz parolingizni oʻzgartirish uchun POST /auth/password dan foydalaning.",
    "guard.delete_self": "Oʻz hisobingizni oʻchira olmaysiz.",
    "guard.own_status": "Oʻzingizning faollik yoki administrator holatingizni oʻzgartira olmaysiz.",
    "query.unknown_parameter": "Nomaʼlum soʻrov parametri.",
    "query.repeated": "Soʻrov parametrlari takrorlanmasligi kerak.",
    "query.page": "`page` musbat butun son boʻlishi kerak.",
    "query.page_past": (
        "`page` oxirgi mavjud sahifadan keyin; natijalarni qidiruv yoki filtrlar bilan toraytiring."
    ),
    "query.integer_range": "`{name}` 1 dan {maximum} gacha boʻlgan butun son boʻlishi kerak.",
    "query.q_length": {
        "one": "`q` koʻpi bilan {count} ta belgidan iborat boʻlishi kerak.",
        "other": "`q` koʻpi bilan {count} ta belgidan iborat boʻlishi kerak.",
    },
    "query.q_control": "`q` da boshqaruv belgilari boʻlmasligi kerak.",
    "query.ordering_count": {
        "one": "`ordering` koʻpi bilan {count} ta maydonni qabul qiladi.",
        "other": "`ordering` koʻpi bilan {count} ta maydonni qabul qiladi.",
    },
    "query.ordering_field": "`ordering` da saralab boʻlmaydigan maydon bor.",
    "query.filter_choice": "Filtr qiymati ruxsat etilgan variantlardan biri emas.",
    "query.unknown_filter": "Nomaʼlum filtr.",
    "query.filter_range_bound": (
        "Oraliq filtri `filter[field][gte]` va `filter[field][lte]` ni qabul qiladi."
    ),
    "query.filter_not_range": "`[gte]` yoki `[lte]` ni faqat oraliq filtrlari qabul qiladi.",
    "query.filter_range_order": (
        "Oraliq filtrining `gte` qiymati `lte` dan keyin boʻlmasligi kerak."
    ),
    "query.filter_number": (
        "Son filtri qiymati oddiy son boʻlishi kerak (raqamlar, ixtiyoriy `-` va oʻnlik "
        "nuqta, koʻpi bilan 40 belgi) va maydon oraligʻida boʻlishi kerak."
    ),
    "query.filter_date": "Sana filtri qiymati `YYYY-MM-DD` koʻrinishidagi sana boʻlishi kerak.",
    "query.filter_datetime": (
        "Sana va vaqt filtri qiymati ISO 8601 sana va vaqti boʻlishi kerak, "
        "`YYYY-MM-DDThh:mm[:ss[.ffffff]]`, ixtiyoriy `Z` yoki `+hh:mm` siljishi bilan."
    ),
    "query.filter_offset": (
        "Bu maydon mahalliy vaqtni saqlaydi: filtr qiymatini UTC siljishisiz yuboring."
    ),
    "query.filter_relation": "Filtr qiymati bogʻliq modelning yaroqli kaliti emas.",
    "query.choices_value": "`value` ni `page` yoki `q` bilan birga berib boʻlmaydi.",
    "query.format": "`format` `csv` yoki `xlsx` boʻlishi kerak.",
    "query.related_pair": "`related_to` va `parent` birga berilishi kerak.",
    "query.related_format": (
        "`related_to` `<model identity>.<relationship>` koʻrinishida boʻlishi kerak."
    ),
    "query.related_panel": "`related_to` bu modelning bogʻliq paneli emas.",
}
