"""Russian messages (ADR-0025 §4).

Ids, placeholders and plural categories (one, few, many, other) match
`en.py`. `other` is the fractional form; FastStudio's counts are integers,
so it is never chosen but is kept correct.
"""

from __future__ import annotations

MESSAGES: dict[str, str | dict[str, str]] = {
    "error.invalid_query": "Некорректный запрос.",
    "error.not_authenticated": "Требуется вход в систему.",
    "error.invalid_credentials": "Неверное имя пользователя или пароль.",
    "error.csrf_failed": "Проверка CSRF не пройдена.",
    "error.forbidden": "Доступ запрещён.",
    "error.out_of_scope": "После этого изменения запись стала бы вам недоступна.",
    "error.action_refused": "Действие отклонено.",
    "error.not_found": "Не найдено.",
    "error.method_not_allowed": "Метод не разрешён.",
    "error.conflict": "Конфликт.",
    "error.self_lockout": "Нельзя лишить доступа самого себя.",
    "error.last_admin": "Должен остаться хотя бы один активный администратор.",
    "error.protected_account": "Эта учётная запись защищена, здесь её изменить нельзя.",
    "error.validation_error": "Некорректные данные.",
    "error.payload_too_large": "Слишком большое тело запроса.",
    "error.rate_limited": "Слишком много запросов.",
    "error.export_too_large": (
        "Слишком много строк для экспорта; сузьте список поиском или фильтрами."
    ),
    "error.internal_error": "Внутренняя ошибка сервера.",
    "error.service_unavailable": "Необходимый сервис недоступен. Повторите попытку чуть позже.",
    "error.storage_full": "Хранилище файлов заполнено.",
    "error.cross_origin": "Запрос с другого источника отклонён.",
    "error.still_referenced": "На эту запись ещё ссылаются связанные записи.",
    "error.upload_running": "Ваша загрузка ещё не завершена.",
    "error.file_too_large": {
        "one": "Размер файла — не более {count} байта.",
        "few": "Размер файла — не более {count} байт.",
        "many": "Размер файла — не более {count} байт.",
        "other": "Размер файла — не более {count} байта.",
    },
    "issue.body_not_json": "Тело запроса должно быть в формате JSON.",
    "issue.invalid_value": "Недопустимое значение.",
    "issue.upload_invalid": "Загрузка недействительна или устарела; загрузите файл снова.",
    "issue.upload_in_use": "Эта загрузка уже используется записью; загрузите файл снова.",
    "issue.foreign_key": "Связанная запись не существует.",
    "issue.links_truncated": {
        "one": "Связей больше {count}; здесь это поле доступно только для чтения.",
        "few": "Связей больше {count}; здесь это поле доступно только для чтения.",
        "many": "Связей больше {count}; здесь это поле доступно только для чтения.",
        "other": "Связей больше {count}; здесь это поле доступно только для чтения.",
    },
    "issue.database_rejected": "База данных отклонила значение.",
    "issue.filename_header": (
        "Передайте имя файла в заголовке X-FastStudio-Filename (UTF-8 с процентным кодированием)."
    ),
    "issue.file_empty": "Файл пуст.",
    "issue.not_an_image": "Файл не является изображением PNG, JPEG, GIF или WebP.",
    "issue.image_type_refused": "Этот тип изображения здесь не принимается.",
    "issue.file_type_refused": "Этот тип файла здесь не принимается.",
    "issue.file_content_mismatch": "Содержимое файла не соответствует его расширению.",
    "issue.too_many_keys": {
        "one": "Не более {count} записи за одно действие.",
        "few": "Не более {count} записей за одно действие.",
        "many": "Не более {count} записей за одно действие.",
        "other": "Не более {count} записи за одно действие.",
    },
    "issue.invalid_key": "Недопустимый ключ.",
    "issue.duplicate_selection": "Каждую запись можно выбрать только один раз.",
    "issue.value_error": "Ошибка значения: {error}",
    "issue.no_nul": "не должно содержать символов NUL",
    "issue.uuid_format": "должно быть UUID вида 8-4-4-4-12 шестнадцатеричных цифр",
    "issue.json_finite": "числа JSON должны быть конечными",
    "issue.json_safe_integer": (
        "целые числа JSON должны быть в пределах ±(2**53 - 1); передавайте большие числа строками"
    ),
    "issue.naive_datetime": "это поле хранит местное время без часового пояса",
    "issue.datetime_range": "дата и время в UTC выходят за допустимый диапазон",
    "issue.duplicate_keys": "не должно содержать повторяющихся ключей",
    "issue.decimal_fit": (
        "должно точно помещаться в столбец: слишком много цифр до или после десятичного разделителя"
    ),
    "pydantic.missing": "Обязательное поле",
    "pydantic.extra_forbidden": "Дополнительные поля не допускаются",
    "pydantic.string_too_short": {
        "one": "Строка должна содержать не менее {count} символа",
        "few": "Строка должна содержать не менее {count} символов",
        "many": "Строка должна содержать не менее {count} символов",
        "other": "Строка должна содержать не менее {count} символа",
    },
    "pydantic.string_too_long": {
        "one": "Строка должна содержать не более {count} символа",
        "few": "Строка должна содержать не более {count} символов",
        "many": "Строка должна содержать не более {count} символов",
        "other": "Строка должна содержать не более {count} символа",
    },
    "pydantic.string_type": "Значение должно быть строкой",
    "pydantic.int_parsing": "Значение должно быть целым числом",
    "pydantic.float_parsing": "Значение должно быть числом",
    "pydantic.decimal_parsing": "Значение должно быть десятичным числом",
    "pydantic.bool_parsing": "Значение должно быть логическим (да или нет)",
    "pydantic.date_parsing": "Значение должно быть датой в формате ГГГГ-ММ-ДД",
    "pydantic.datetime_parsing": "Значение должно быть датой и временем",
    "pydantic.greater_than_equal": "Значение должно быть не меньше {ge}",
    "pydantic.less_than_equal": "Значение должно быть не больше {le}",
    "pydantic.enum": "Допустимые значения: {expected}",
    "pydantic.literal_error": "Допустимые значения: {expected}",
    "action.delete_selected.label": "Удалить выбранные",
    "action.delete_selected.confirm": "Удалить выбранные записи? Это действие нельзя отменить.",
    "action.delete_selected.result": {
        "one": "Удалено: {count}",
        "few": "Удалено: {count}",
        "many": "Удалено: {count}",
        "other": "Удалено: {count}",
    },
    "dashboard.none": "(нет)",
    "dashboard.other": "Прочее",
    "dashboard.count": "Количество",
    "dashboard.yes": "Да",
    "dashboard.no": "Нет",
    "export.label_column": "{label} (подпись)",
    "error.export_rows": {
        "one": "Можно экспортировать не более {limit} строки; сузьте список поиском или фильтрами.",
        "few": "Можно экспортировать не более {limit} строк; сузьте список поиском или фильтрами.",
        "many": "Можно экспортировать не более {limit} строк; сузьте список поиском или фильтрами.",
        "other": (
            "Можно экспортировать не более {limit} строки; сузьте список поиском или фильтрами."
        ),
    },
    "error.export_running": "Ваш экспорт ещё выполняется.",
    "issue.excel_extra": "Для экспорта в Excel нужен дополнительный пакет faststudio[excel].",
    "password.empty": "Введите пароль.",
    "password.max_length": {
        "one": "Используйте не более {count} символа.",
        "few": "Используйте не более {count} символов.",
        "many": "Используйте не более {count} символов.",
        "other": "Используйте не более {count} символа.",
    },
    "password.nul": "Удалите символ NUL.",
    "password.min_length": {
        "one": "Используйте не менее {count} символа.",
        "few": "Используйте не менее {count} символов.",
        "many": "Используйте не менее {count} символов.",
        "other": "Используйте не менее {count} символа.",
    },
    "password.numeric": "Пароль не должен состоять только из цифр.",
    "password.similar": "Пароль слишком похож на имя или e-mail учётной записи.",
    "password.common": "Этот пароль слишком распространён.",
    "issue.current_incorrect": "Текущий пароль неверен.",
    "issue.password_reused": "Выберите пароль, который вы здесь ещё не использовали.",
    "error.set_own": "Чтобы сменить свой пароль, используйте POST /auth/password.",
    "guard.delete_self": "Нельзя удалить собственную учётную запись.",
    "guard.own_status": "Нельзя изменить собственный статус активности или администратора.",
    "query.unknown_parameter": "Неизвестный параметр запроса.",
    "query.repeated": "Параметры запроса не должны повторяться.",
    "query.page": "`page` должен быть положительным целым числом.",
    "query.page_past": (
        "`page` указывает за последнюю доступную страницу; сузьте результаты поиском или фильтрами."
    ),
    "query.integer_range": "`{name}` должен быть целым числом от 1 до {maximum}.",
    "query.q_length": {
        "one": "`q` должен содержать не более {count} символа.",
        "few": "`q` должен содержать не более {count} символов.",
        "many": "`q` должен содержать не более {count} символов.",
        "other": "`q` должен содержать не более {count} символа.",
    },
    "query.q_control": "`q` не должен содержать управляющих символов.",
    "query.ordering_count": {
        "one": "`ordering` принимает не более {count} поля.",
        "few": "`ordering` принимает не более {count} полей.",
        "many": "`ordering` принимает не более {count} полей.",
        "other": "`ordering` принимает не более {count} поля.",
    },
    "query.ordering_field": "`ordering` содержит поле, по которому нельзя сортировать.",
    "query.filter_choice": "Значение фильтра не входит в число допустимых.",
    "query.unknown_filter": "Неизвестный фильтр.",
    "query.filter_range_bound": (
        "Фильтр по диапазону принимает `filter[field][gte]` и `filter[field][lte]`."
    ),
    "query.filter_not_range": "`[gte]` и `[lte]` принимают только фильтры по диапазону.",
    "query.filter_range_order": "`gte` фильтра по диапазону не должен быть больше `lte`.",
    "query.filter_number": (
        "Значение числового фильтра должно быть обычным числом (цифры, необязательные `-`"
        " и десятичная точка, не более 40 символов) в пределах диапазона поля."
    ),
    "query.filter_date": "Значение фильтра по дате должно быть датой в виде `YYYY-MM-DD`.",
    "query.filter_datetime": (
        "Значение фильтра по дате и времени должно быть датой и временем ISO 8601, "
        "`YYYY-MM-DDThh:mm[:ss[.ffffff]]`, с необязательным смещением `Z` или `+hh:mm`."
    ),
    "query.filter_offset": (
        "Это поле хранит местное время: передайте значение фильтра без смещения от UTC."
    ),
    "query.filter_relation": "Значение фильтра не является допустимым ключом связанной модели.",
    "query.choices_value": "`value` нельзя сочетать с `page` или `q`.",
    "query.format": "`format` должен быть `csv` или `xlsx`.",
    "query.related_pair": "`related_to` и `parent` должны передаваться вместе.",
    "query.related_format": "`related_to` должен иметь вид `<model identity>.<relationship>`.",
    "query.related_panel": "`related_to` не является связанной панелью этой модели.",
}
