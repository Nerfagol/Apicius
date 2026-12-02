from enum import Enum

from sqlalchemy import Enum as SAEnum


def enum_column(enum_type: type[Enum]) -> SAEnum:
    enum_values = [item.value for item in enum_type]
    return SAEnum(
        enum_type,
        values_callable=lambda values: [item.value for item in values],
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        length=max(32, *(len(value) for value in enum_values)),
    )
