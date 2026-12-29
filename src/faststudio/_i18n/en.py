"""English messages: the source catalog (ADR-0025 §4).

Ids are stable; `{name}` placeholders are the only parameters a message
takes. A plural entry maps CLDR categories (`one`, `other`) to texts and
takes `{count}`. Every other catalog has exactly these ids and placeholders
(tests/unit/i18n/test_catalogs.py).

The `pydantic.*` entries are never used for English: Pydantic's own text
passes through unchanged there. They are the source text for `uz` and `ru`.
"""

from __future__ import annotations

MESSAGES: dict[str, str | dict[str, str]] = {
    # --- error messages (`api/errors.py` `_MESSAGES` and route messages)
    "error.invalid_query": "Invalid request.",
    "error.not_authenticated": "Authentication required.",
    "error.invalid_credentials": "Invalid username or password.",
    "error.csrf_failed": "CSRF validation failed.",
    "error.forbidden": "Forbidden.",
    "error.out_of_scope": "After this change you could no longer see the record.",
    "error.action_refused": "The action was refused.",
    "error.not_found": "Not found.",
    "error.method_not_allowed": "Method not allowed.",
    "error.conflict": "Conflict.",
    "error.self_lockout": "You cannot remove your own access.",
    "error.last_admin": "At least one active admin must remain.",
    "error.protected_account": "This account is protected and cannot be changed here.",
    "error.validation_error": "Invalid input.",
    "error.payload_too_large": "Request body too large.",
    "error.rate_limited": "Too many requests.",
    "error.export_too_large": "Too many rows to export; narrow the list with search or filters.",
    "error.internal_error": "Internal server error.",
    "error.service_unavailable": "A required service is unavailable. Try again shortly.",
    "error.storage_full": "The file storage is full.",
    "error.cross_origin": "Cross-origin request rejected.",
    "error.still_referenced": "Related records still reference this record.",
    "error.upload_running": "An upload of yours is still running.",
    "error.file_too_large": {
        "one": "The file must be at most {count} bytes.",
        "other": "The file must be at most {count} bytes.",
    },
    # --- validation issues of writes, uploads and actions
    "issue.body_not_json": "Body must be JSON.",
    "issue.invalid_value": "Invalid value.",
    "issue.upload_invalid": "The upload is invalid or has expired; upload the file again.",
    "issue.upload_in_use": "This upload is already used by a record; upload the file again.",
    "issue.foreign_key": "Referenced record does not exist.",
    "issue.links_truncated": {
        "one": "More than {count} links exist; this field is read-only here.",
        "other": "More than {count} links exist; this field is read-only here.",
    },
    "issue.database_rejected": "The database rejected a value.",
    "issue.filename_header": (
        "Send the file's name, percent-encoded UTF-8, in X-FastStudio-Filename."
    ),
    "issue.file_empty": "The file is empty.",
    "issue.not_an_image": "The file is not a PNG, JPEG, GIF or WebP image.",
    "issue.image_type_refused": "This image type is not accepted here.",
    "issue.file_type_refused": "This file type is not accepted here.",
    "issue.file_content_mismatch": "The file's content does not match its extension.",
    "issue.too_many_keys": {
        "one": "At most {count} records per action.",
        "other": "At most {count} records per action.",
    },
    "issue.invalid_key": "Not a valid key.",
    "issue.duplicate_selection": "Each record may be selected once.",
    # --- write-schema validators (`schemas/_dynamic.py`), wrapped by `issue.value_error`
    "issue.value_error": "Value error, {error}",
    "issue.no_nul": "must not contain NUL characters",
    "issue.uuid_format": "must be a UUID in the form 8-4-4-4-12 hexadecimal digits",
    "issue.json_finite": "JSON numbers must be finite",
    "issue.json_safe_integer": (
        "JSON integers must be within ±(2**53 - 1); send larger numbers as strings"
    ),
    "issue.naive_datetime": "this field stores local time without a timezone",
    "issue.datetime_range": "the date and time is out of range in UTC",
    "issue.duplicate_keys": "must not contain duplicate keys",
    "issue.decimal_fit": (
        "must fit the column exactly: too many digits before or after the decimal point"
    ),
    # --- Pydantic issues (`_i18n/issues.py`); English keeps Pydantic's own text
    "pydantic.missing": "Field required",
    "pydantic.extra_forbidden": "Extra inputs are not permitted",
    "pydantic.string_too_short": {
        "one": "String should have at least {count} character",
        "other": "String should have at least {count} characters",
    },
    "pydantic.string_too_long": {
        "one": "String should have at most {count} character",
        "other": "String should have at most {count} characters",
    },
    "pydantic.string_type": "Input should be a valid string",
    "pydantic.int_parsing": "Input should be a valid integer, unable to parse string as an integer",
    "pydantic.float_parsing": "Input should be a valid number, unable to parse string as a number",
    "pydantic.decimal_parsing": "Input should be a valid decimal",
    "pydantic.bool_parsing": "Input should be a valid boolean, unable to interpret input",
    "pydantic.date_parsing": "Input should be a valid date in the format YYYY-MM-DD",
    "pydantic.datetime_parsing": "Input should be a valid datetime",
    "pydantic.greater_than_equal": "Input should be greater than or equal to {ge}",
    "pydantic.less_than_equal": "Input should be less than or equal to {le}",
    "pydantic.enum": "Input should be {expected}",
    "pydantic.literal_error": "Input should be {expected}",
    # --- the built-in delete_selected action
    "action.delete_selected.label": "Delete selected",
    "action.delete_selected.confirm": "Delete the selected records? This cannot be undone.",
    "action.delete_selected.result": {
        "one": "Deleted: {count}",
        "other": "Deleted: {count}",
    },
    # --- dashboard texts
    "dashboard.none": "(none)",
    "dashboard.other": "Other",
    "dashboard.count": "Count",
    "dashboard.yes": "Yes",
    "dashboard.no": "No",
    # --- exports (always in default_locale)
    "export.label_column": "{label} (label)",
    "error.export_rows": {
        "one": "At most {limit} rows can be exported; narrow the list with search or filters.",
        "other": "At most {limit} rows can be exported; narrow the list with search or filters.",
    },
    "error.export_running": "An export of yours is still running.",
    "issue.excel_extra": "Excel export needs the faststudio[excel] extra.",
    # --- passwords (validators, limits and the password routes)
    "password.empty": "Enter a password.",
    "password.max_length": {
        "one": "Use at most {count} characters.",
        "other": "Use at most {count} characters.",
    },
    "password.nul": "Remove the NUL character.",
    "password.min_length": {
        "one": "Use at least {count} characters.",
        "other": "Use at least {count} characters.",
    },
    "password.numeric": "Do not use only digits.",
    "password.similar": "Make the password less similar to the account's name or email.",
    "password.common": "This password is too common.",
    "issue.current_incorrect": "The current password is incorrect.",
    "issue.password_reused": "Choose a password you have not used here.",
    "error.set_own": "Use POST /auth/password to change your own password.",
    # --- the account guard (FlagAccountGuard)
    "guard.delete_self": "You cannot delete your own account.",
    "guard.own_status": "You cannot change your own active or admin status.",
    # --- list and query parameters
    "query.unknown_parameter": "Unknown query parameter.",
    "query.repeated": "Query parameters must not be repeated.",
    "query.page": "`page` must be a positive integer.",
    "query.page_past": (
        "`page` is past the last reachable page; narrow the results with search or filters."
    ),
    "query.integer_range": "`{name}` must be an integer between 1 and {maximum}.",
    "query.q_length": {
        "one": "`q` must be at most {count} characters.",
        "other": "`q` must be at most {count} characters.",
    },
    "query.q_control": "`q` must not contain control characters.",
    "query.ordering_count": {
        "one": "`ordering` accepts at most {count} fields.",
        "other": "`ordering` accepts at most {count} fields.",
    },
    "query.ordering_field": "`ordering` contains a field that cannot be sorted.",
    "query.filter_choice": "A filter value is not one of the allowed choices.",
    "query.unknown_filter": "Unknown filter.",
    "query.filter_range_bound": (
        "A range filter takes `filter[field][gte]` and `filter[field][lte]`."
    ),
    "query.filter_not_range": "Only range filters take `[gte]` or `[lte]`.",
    "query.filter_range_order": "A range filter's `gte` must not be after its `lte`.",
    "query.filter_number": (
        "A number filter value must be a plain number (digits, an optional `-` and "
        "decimal point, at most 40 characters) within the field's range."
    ),
    "query.filter_date": "A date filter value must be a date as `YYYY-MM-DD`.",
    "query.filter_datetime": (
        "A datetime filter value must be an ISO 8601 date and time, "
        "`YYYY-MM-DDThh:mm[:ss[.ffffff]]`, with an optional `Z` or `+hh:mm` offset."
    ),
    "query.filter_offset": (
        "This field stores local times: send the datetime filter value without a UTC offset."
    ),
    "query.filter_relation": "A filter value is not a valid key of the related model.",
    "query.choices_value": "`value` cannot be combined with `page` or `q`.",
    "query.format": "`format` must be `csv` or `xlsx`.",
    "query.related_pair": "`related_to` and `parent` must be given together.",
    "query.related_format": "`related_to` must be `<model identity>.<relationship>`.",
    "query.related_panel": "`related_to` is not a related panel of this model.",
}
