"""Fixed messages the bot sends on its own (reminders, questions, fee requests).

The agent writes everything else itself. Keep these short and human, no buttons.
"""

TEXTS: dict[str, dict[str, str]] = {
    "booking_request": {
        "ru": (
            "Новая запись №{id}: {client}, {service}, {when}.\n"
            "Подтверждаете? Ответьте «да» или «нет»."
        ),
        "uz": (
            "Yangi yozilish №{id}: {client}, {service}, {when}.\n"
            "Tasdiqlaysizmi? «ha» yoki «yo'q» deb javob bering."
        ),
    },
    "booking_nudge": {
        "ru": "Клиент ждёт ответа по записи №{id} ({client}, {when}). Подтверждаете?",
        "uz": "Mijoz №{id} yozilish bo'yicha javob kutmoqda ({client}, {when}). Tasdiqlaysizmi?",
    },
    "booking_confirmed_client": {
        "ru": "Готово, вы записаны: {service} в «{shop}», {when}. Адрес: {address}. Напомню заранее.",
        "uz": "Tayyor, siz yozildingiz: {service}, «{shop}», {when}. Manzil: {address}. Oldindan eslataman.",
    },
    "booking_declined_client": {
        "ru": "К сожалению, «{shop}» не сможет принять вас {when}. Давайте подберём другое время?",
        "uz": "Afsuski, «{shop}» sizni {when} qabul qila olmaydi. Boshqa vaqt tanlaymizmi?",
    },
    "booking_expired_client": {
        "ru": "Мастер так и не подтвердил время {when}, поэтому запись снята. Подобрать другое время?",
        "uz": "Usta {when} vaqtini tasdiqlamadi, shuning uchun yozilish bekor qilindi. Boshqa vaqt tanlaymizmi?",
    },
    "booking_expired_owner": {
        "ru": "Запись №{id} ({client}, {when}) снята: ответа не было. Слот снова свободен.",
        "uz": "№{id} yozilish ({client}, {when}) bekor qilindi: javob bo'lmadi. Vaqt yana bo'sh.",
    },
    "booking_cancelled_owner": {
        "ru": "Клиент {client} отменил запись №{id} на {when}. Слот снова свободен.",
        "uz": "Mijoz {client} №{id} yozilishni ({when}) bekor qildi. Vaqt yana bo'sh.",
    },
    "remind_day": {
        "ru": "Напоминаю: завтра в {time} у вас {service} в «{shop}». Адрес: {address}.",
        "uz": "Eslatma: ertaga soat {time} da «{shop}» da {service}. Manzil: {address}.",
    },
    "remind_hours": {
        "ru": "Через пару часов, в {time}, у вас {service} в «{shop}». Адрес: {address}. Ждём вас!",
        "uz": "Bir-ikki soatdan keyin, soat {time} da «{shop}» da {service}. Manzil: {address}. Kutamiz!",
    },
    "visit_question": {
        "ru": "Клиент {client} пришёл на запись №{id} ({when})? Ответьте «пришёл» или «не пришёл».",
        "uz": "Mijoz {client} №{id} yozilishga ({when}) keldimi? «keldi» yoki «kelmadi» deb javob bering.",
    },
    "fee_request": {
        "ru": (
            "Спасибо! За визит №{booking_id} комиссия {amount} сум.\n"
            "Переведите на карту {card} ({holder}) и пришлите сюда скриншот перевода."
        ),
        "uz": (
            "Rahmat! №{booking_id} tashrif uchun komissiya {amount} so'm.\n"
            "{card} kartaga ({holder}) o'tkazing va bu yerga o'tkazma skrinshotini yuboring."
        ),
    },
    "fee_reminder": {
        "ru": "Напоминаю про комиссию {amount} сум за визит №{booking_id}: карта {card}. Пришлите скриншот после перевода.",
        "uz": "№{booking_id} tashrif uchun {amount} so'm komissiya haqida eslatma: karta {card}. O'tkazmadan keyin skrinshot yuboring.",
    },
    "fee_paid": {
        "ru": "Оплату {amount} сум за визит №{booking_id} получили, спасибо!",
        "uz": "№{booking_id} tashrif uchun {amount} so'm to'lov qabul qilindi, rahmat!",
    },
    "fee_rejected": {
        "ru": "Перевод за визит №{booking_id} ({amount} сум) пока не пришёл на карту. Проверьте, пожалуйста, и пришлите скриншот ещё раз.",
        "uz": "№{booking_id} tashrif uchun o'tkazma ({amount} so'm) hali kartaga kelmadi. Iltimos, tekshirib, skrinshotni qayta yuboring.",
    },
    "error": {
        "ru": "Извините, у меня сейчас заминка. Напишите ещё раз чуть позже.",
        "uz": "Kechirasiz, hozir biroz muammo bor. Birozdan keyin yana yozing.",
    },
}


def t(key: str, lang: str, **kwargs) -> str:
    variants = TEXTS[key]
    return variants.get(lang, variants["ru"]).format(**kwargs)


def money(amount: int) -> str:
    return f"{amount:,}".replace(",", " ")
