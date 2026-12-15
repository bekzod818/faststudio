"""Russian messages (ADR-0025 §4).

An English copy until M53 translates it; ids, placeholders and plural
categories (one, few, many, other) must match `en.py`.
"""

from __future__ import annotations

MESSAGES: dict[str, str | dict[str, str]] = {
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
    "error.validation_error": "Invalid input.",
    "error.payload_too_large": "Request body too large.",
    "error.rate_limited": "Too many requests.",
    "error.export_too_large": "Too many rows to export; narrow the list with search or filters.",
    "error.internal_error": "Internal server error.",
    "error.service_unavailable": "A required service is unavailable. Try again shortly.",
    "error.cross_origin": "Cross-origin request rejected.",
    "error.still_referenced": "Related records still reference this record.",
    "error.upload_running": "An upload of yours is still running.",
    "error.file_too_large": {
        "one": "The file must be at most {count} bytes.",
        "few": "The file must be at most {count} bytes.",
        "many": "The file must be at most {count} bytes.",
        "other": "The file must be at most {count} bytes.",
    },
    "issue.body_not_json": "Body must be JSON.",
    "issue.invalid_value": "Invalid value.",
    "issue.upload_invalid": "The upload is invalid or has expired; upload the file again.",
    "issue.upload_in_use": "This upload is already used by a record; upload the file again.",
    "issue.foreign_key": "Referenced record does not exist.",
    "issue.links_truncated": {
        "one": "More than {count} links exist; this field is read-only here.",
        "few": "More than {count} links exist; this field is read-only here.",
        "many": "More than {count} links exist; this field is read-only here.",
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
        "few": "At most {count} records per action.",
        "many": "At most {count} records per action.",
        "other": "At most {count} records per action.",
    },
    "issue.invalid_key": "Not a valid key.",
    "issue.duplicate_selection": "Each record may be selected once.",
    "issue.value_error": "Value error, {error}",
    "issue.no_nul": "must not contain NUL characters",
    "issue.uuid_format": "must be a UUID in the form 8-4-4-4-12 hexadecimal digits",
    "issue.json_finite": "JSON numbers must be finite",
    "issue.json_safe_integer": (
        "JSON integers must be within ±(2**53 - 1); send larger numbers as strings"
    ),
    "issue.naive_datetime": "this field stores local time without a timezone",
    "issue.duplicate_keys": "must not contain duplicate keys",
    "pydantic.missing": "Field required",
    "pydantic.extra_forbidden": "Extra inputs are not permitted",
    "pydantic.string_too_short": {
        "one": "String should have at least {count} character",
        "few": "String should have at least {count} characters",
        "many": "String should have at least {count} characters",
        "other": "String should have at least {count} characters",
    },
    "pydantic.string_too_long": {
        "one": "String should have at most {count} character",
        "few": "String should have at most {count} characters",
        "many": "String should have at most {count} characters",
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
}
