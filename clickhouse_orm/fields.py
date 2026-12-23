from __future__ import annotations

import datetime
import re
from calendar import timegm
from decimal import Decimal, localcontext
from enum import Enum
from ipaddress import IPv4Address, IPv6Address
from logging import getLogger
from uuid import UUID

import pytz
from pytz import BaseTzInfo

from .compiler import resolve_ddl_target
from .funcs import F, FunctionOperatorsMixin
from .utils import comma_join, escape, get_subclass_names, parse_array, string_or_func, unescape_quoted

logger = getLogger("clickhouse_orm")


class Field(FunctionOperatorsMixin):
    """
    Abstract base class for all field types.
    """

    name = None  # this is set by the parent model
    parent = None  # this is set by the parent model
    creation_counter = 0  # used for keeping the model fields ordered
    class_default = 0  # should be overridden by concrete subclasses
    db_type = None  # should be overridden by concrete subclasses

    def __init__(self, default=None, alias=None, materialized=None, readonly=None, codec=None):
        assert [default, alias, materialized].count(None) >= 2, (
            "Only one of default, alias and materialized parameters can be given"
        )
        assert alias is None or isinstance(alias, F) or isinstance(alias, str) and alias != "", (
            "Alias parameter must be a string or function object, if given"
        )
        assert (
            materialized is None or isinstance(materialized, F) or isinstance(materialized, str) and materialized != ""
        ), "Materialized parameter must be a string or function object, if given"
        assert readonly is None or type(readonly) is bool, "readonly parameter must be bool if given"
        assert codec is None or isinstance(codec, str) and codec != "", "Codec field must be string, if given"
        if alias:
            assert codec is None, "Codec cannot be used for alias fields"

        self.creation_counter = Field.creation_counter
        Field.creation_counter += 1
        self.default = self.class_default if default is None else default
        self.alias = alias
        self.materialized = materialized
        self.readonly = bool(self.alias or self.materialized or readonly)
        self.codec = codec

    def __str__(self):
        return self.name

    def __repr__(self):
        return "<%s>" % self.__class__.__name__

    def to_python(self, value, timezone_in_use):
        """
        Converts the input value into the expected Python data type, raising ValueError if the
        data can't be converted. Returns the converted value. Subclasses should override this.
        The timezone_in_use parameter should be consulted when parsing datetime fields.
        """
        return value  # pragma: no cover

    def validate(self, value):
        """
        Called after to_python to validate that the value is suitable for the field's database type.
        Subclasses should override this.
        """
        pass

    def _range_check(self, value, min_value, max_value):
        """
        Utility method to check that the given value is between min_value and max_value.
        """
        if value < min_value or value > max_value:
            raise ValueError(
                "%s out of range - %s is not between %s and %s" % (self.__class__.__name__, value, min_value, max_value)
            )

    def to_db_string(self, value, quote=True):
        """
        Returns the field's value prepared for writing to the database.
        When quote is true, strings are surrounded by single quotes.
        """
        return escape(value, quote)

    def get_sql(self, with_default_expression=True, db=None, *, capabilities=None):
        """
        Returns an SQL expression describing the field (e.g. for CREATE TABLE).

        - `with_default_expression`: If True, adds default value to sql.
            It doesn't affect fields with alias and materialized values.
        - `db`: deprecated, pass `capabilities` instead.
        - `capabilities`: a `ServerCapabilities` used for checking supported features.
          When omitted, optional features (codecs, LowCardinality) are not used.
        """
        if db is not None:
            _, capabilities = resolve_ddl_target(db, capabilities, "Field.get_sql")
        return self._get_sql(with_default_expression, capabilities)

    def _get_sql(self, with_default_expression, capabilities):
        sql = self.db_type
        args = self.get_db_type_args()
        if args:
            sql += "(%s)" % comma_join(args)
        if with_default_expression:
            sql += self._extra_params(capabilities)
        return sql

    def get_db_type_args(self):
        """Returns field type arguments"""
        return []

    def _param_type(self):
        """The ClickHouse type used for query parameters holding a (non-NULL) value of this field."""
        return self._get_sql(False, None)

    def _is_nullable(self):
        return False

    def _param_text(self, value):
        """Encodes a value (already converted by `to_python`) as the text of a query parameter."""
        return self.to_db_string(value, quote=False)

    def _extra_params(self, capabilities):
        sql = ""
        if self.alias:
            sql += " ALIAS %s" % string_or_func(self.alias)
        elif self.materialized:
            sql += " MATERIALIZED %s" % string_or_func(self.materialized)
        elif isinstance(self.default, F):
            sql += " DEFAULT %s" % self.default.to_sql()
        elif self.default:
            default = self.to_db_string(self.default)
            sql += " DEFAULT %s" % default
        if self.codec and capabilities and capabilities.has_codec_support and not self.alias:
            sql += " CODEC(%s)" % self.codec
        return sql

    def isinstance(self, types):
        """
        Checks if the instance if one of the types provided or if any of the inner_field child is one of the types
        provided, returns True if field or any inner_field is one of ths provided, False otherwise

        - `types`: Iterable of types to check inclusion of instance

        Returns: Boolean
        """
        if isinstance(self, types):
            return True
        inner_field = getattr(self, "inner_field", None)
        while inner_field:
            if isinstance(inner_field, types):
                return True
            inner_field = getattr(inner_field, "inner_field", None)
        return False


class StringField(Field):
    class_default = ""
    db_type = "String"

    def to_python(self, value, timezone_in_use):
        if isinstance(value, str):
            return value
        if isinstance(value, bytes):
            return value.decode("utf-8")
        raise ValueError("Invalid value for %s: %r" % (self.__class__.__name__, value))


class FixedStringField(StringField):
    def __init__(self, length, default=None, alias=None, materialized=None, readonly=None):
        self._length = length
        self.db_type = "FixedString(%d)" % length
        super().__init__(default, alias, materialized, readonly)

    def to_python(self, value, timezone_in_use):
        value = super().to_python(value, timezone_in_use)
        return value.rstrip("\0")

    def validate(self, value):
        if isinstance(value, str):
            value = value.encode("utf-8")
        if len(value) > self._length:
            raise ValueError("Value of %d bytes is too long for FixedStringField(%d)" % (len(value), self._length))


class DateField(Field):
    min_value = datetime.date(1970, 1, 1)
    max_value = datetime.date(2105, 12, 31)
    class_default = min_value
    db_type = "Date"

    def to_python(self, value, timezone_in_use):
        if isinstance(value, datetime.datetime):
            return value.astimezone(pytz.utc).date() if value.tzinfo else value.date()
        if isinstance(value, datetime.date):
            return value
        if isinstance(value, int):
            return DateField.class_default + datetime.timedelta(days=value)
        if isinstance(value, str):
            if value == "0000-00-00":
                return DateField.min_value
            return datetime.datetime.strptime(value, "%Y-%m-%d").date()
        raise ValueError("Invalid value for %s - %r" % (self.__class__.__name__, value))

    def validate(self, value):
        self._range_check(value, DateField.min_value, DateField.max_value)

    def to_db_string(self, value, quote=True):
        return escape(value.isoformat(), quote)


class DateTimeField(Field):
    class_default = datetime.datetime.fromtimestamp(0, pytz.utc)
    db_type = "DateTime"

    def __init__(self, default=None, alias=None, materialized=None, readonly=None, codec=None, timezone=None):
        super().__init__(default, alias, materialized, readonly, codec)
        # assert not timezone, 'Temporarily field timezone is not supported'
        if timezone:
            timezone = timezone if isinstance(timezone, BaseTzInfo) else pytz.timezone(timezone)
        self.timezone = timezone

    def get_db_type_args(self):
        args = []
        if self.timezone:
            args.append(escape(self.timezone.zone))
        return args

    def to_python(self, value, timezone_in_use):
        """
        Naive values (datetimes, dates and strings without an offset) are wall-clock times in the column's timezone:
        they are localized to the field's `timezone` if it has one, and are otherwise kept naive (ClickHouse then
        interprets them in the server's timezone). Aware datetimes are kept as they are, and Unix timestamps are
        returned in UTC. `timezone_in_use` is ignored.
        """
        if isinstance(value, datetime.datetime):
            return self._localize(value)
        if isinstance(value, datetime.date):
            return self._localize(datetime.datetime(value.year, value.month, value.day))
        if isinstance(value, int):
            return self._from_timestamp(value)
        if isinstance(value, str):
            if value == "0000-00-00 00:00:00":
                return self.class_default
            if len(value) == 10:
                try:
                    return self._from_timestamp(int(value))
                except ValueError:
                    pass
            return self._localize(datetime.datetime.fromisoformat(value))
        raise ValueError("Invalid value for %s - %r" % (self.__class__.__name__, value))

    def _localize(self, value):
        if self.timezone is None or (value.tzinfo is not None and value.utcoffset() is not None):
            return value
        return self.timezone.localize(value.replace(tzinfo=None))

    @staticmethod
    def _from_timestamp(timestamp):
        return datetime.datetime.fromtimestamp(timestamp, pytz.utc)

    @staticmethod
    def _is_naive(value):
        return value.tzinfo is None or value.utcoffset() is None

    def to_db_string(self, value, quote=True):
        """
        Naive values are written as wall-clock times (`YYYY-MM-DD HH:MM:SS`), which ClickHouse interprets in the
        column's timezone, and aware values as Unix timestamps.
        """
        if self._is_naive(value):
            return escape(value.isoformat(" ", "seconds"), quote)
        return escape("%010d" % timegm(value.utctimetuple()), quote)


class DateTime64Field(DateTimeField):
    db_type = "DateTime64"

    def __init__(
        self, default=None, alias=None, materialized=None, readonly=None, codec=None, timezone=None, precision=6
    ):
        super().__init__(default, alias, materialized, readonly, codec, timezone)
        assert precision is None or isinstance(precision, int), "Precision must be int type"
        self.precision = precision

    def get_db_type_args(self):
        args = [str(self.precision)]
        if self.timezone:
            args.append(escape(self.timezone.zone))
        return args

    def to_db_string(self, value, quote=True):
        """
        Naive values are written as wall-clock times (`YYYY-MM-DD HH:MM:SS.ffffff`), which ClickHouse interprets in
        the column's timezone, and aware values as Unix timestamps (`0000000000.000000`), with as many fractional
        digits as the field's precision.
        """
        precision = self.precision or 0
        if self._is_naive(value):
            text = value.isoformat(" ", "seconds")
            if precision:
                text += "." + ("%06d" % value.microsecond)[:precision].ljust(precision, "0")
            return escape(text, quote)
        return escape(
            "{timestamp:0{width}.{precision}f}".format(
                timestamp=value.timestamp(), width=11 + precision, precision=precision
            ),
            quote,
        )

    def to_python(self, value, timezone_in_use):
        try:
            return super().to_python(value, timezone_in_use)
        except ValueError:
            if isinstance(value, float):
                return self._from_timestamp(value)
            if isinstance(value, str):
                left_part = value.split(".")[0]
                if left_part == "0000-00-00 00:00:00":
                    return self.class_default
                if len(left_part) == 10:
                    try:
                        return self._from_timestamp(float(value))
                    except ValueError:
                        pass
            raise


class BaseIntField(Field):
    """
    Abstract base class for all integer-type fields.
    """

    def to_python(self, value, timezone_in_use):
        try:
            return int(value)
        except Exception:
            raise ValueError("Invalid value for %s - %r" % (self.__class__.__name__, value))

    def to_db_string(self, value, quote=True):
        # There's no need to call escape since numbers do not contain
        # special characters, and never need quoting
        return str(value)

    def validate(self, value):
        self._range_check(value, self.min_value, self.max_value)


class UInt8Field(BaseIntField):
    min_value = 0
    max_value = 2**8 - 1
    db_type = "UInt8"


class UInt16Field(BaseIntField):
    min_value = 0
    max_value = 2**16 - 1
    db_type = "UInt16"


class UInt32Field(BaseIntField):
    min_value = 0
    max_value = 2**32 - 1
    db_type = "UInt32"


class UInt64Field(BaseIntField):
    min_value = 0
    max_value = 2**64 - 1
    db_type = "UInt64"


class Int8Field(BaseIntField):
    min_value = -(2**7)
    max_value = 2**7 - 1
    db_type = "Int8"


class Int16Field(BaseIntField):
    min_value = -(2**15)
    max_value = 2**15 - 1
    db_type = "Int16"


class Int32Field(BaseIntField):
    min_value = -(2**31)
    max_value = 2**31 - 1
    db_type = "Int32"


class Int64Field(BaseIntField):
    min_value = -(2**63)
    max_value = 2**63 - 1
    db_type = "Int64"


class BaseFloatField(Field):
    """
    Abstract base class for all float-type fields.
    """

    def to_python(self, value, timezone_in_use):
        try:
            return float(value)
        except Exception:
            raise ValueError("Invalid value for %s - %r" % (self.__class__.__name__, value))

    def to_db_string(self, value, quote=True):
        # There's no need to call escape since numbers do not contain
        # special characters, and never need quoting
        return str(value)


class Float32Field(BaseFloatField):
    db_type = "Float32"


class Float64Field(BaseFloatField):
    db_type = "Float64"


class DecimalField(Field):
    """
    Base class for all decimal fields. Can also be used directly.
    """

    def __init__(self, precision, scale, default=None, alias=None, materialized=None, readonly=None):
        assert 1 <= precision <= 38, "Precision must be between 1 and 38"
        assert 0 <= scale <= precision, "Scale must be between 0 and the given precision"
        self.precision = precision
        self.scale = scale
        self.db_type = "Decimal(%d,%d)" % (self.precision, self.scale)
        with localcontext() as ctx:
            ctx.prec = 38
            self.exp = Decimal(10) ** -self.scale  # for rounding to the required scale
            self.max_value = Decimal(10 ** (self.precision - self.scale)) - self.exp
            self.min_value = -self.max_value
        super().__init__(default, alias, materialized, readonly)

    def to_python(self, value, timezone_in_use):
        if not isinstance(value, Decimal):
            try:
                value = Decimal(value)
            except Exception:
                raise ValueError("Invalid value for %s - %r" % (self.__class__.__name__, value))
        if not value.is_finite():
            raise ValueError("Non-finite value for %s - %r" % (self.__class__.__name__, value))
        return self._round(value)

    def to_db_string(self, value, quote=True):
        # There's no need to call escape since numbers do not contain
        # special characters, and never need quoting
        return str(value)

    def _round(self, value):
        return value.quantize(self.exp)

    def validate(self, value):
        self._range_check(value, self.min_value, self.max_value)


class Decimal32Field(DecimalField):
    def __init__(self, scale, default=None, alias=None, materialized=None, readonly=None):
        super().__init__(9, scale, default, alias, materialized, readonly)
        self.db_type = "Decimal32(%d)" % scale


class Decimal64Field(DecimalField):
    def __init__(self, scale, default=None, alias=None, materialized=None, readonly=None):
        super().__init__(18, scale, default, alias, materialized, readonly)
        self.db_type = "Decimal64(%d)" % scale


class Decimal128Field(DecimalField):
    def __init__(self, scale, default=None, alias=None, materialized=None, readonly=None):
        super().__init__(38, scale, default, alias, materialized, readonly)
        self.db_type = "Decimal128(%d)" % scale


_ENUM_MEMBER = re.compile(r"'((?:[^'\\]|\\.)*)'\s*=\s*(-?\d+)", re.DOTALL)


def _create_ad_hoc_enum(members):
    """Returns an `Enum` with exactly the given members, or `None` if Python does not support some of their names."""
    try:
        enum_cls = Enum("AdHocEnum", members)
    except (TypeError, ValueError):
        return None
    # Some reserved names (e.g. "__x__") do not raise an error, but become attributes instead of members
    return enum_cls if list(enum_cls.__members__) == list(members) else None


class BaseEnumField(Field):
    """
    Abstract base class for all enum-type fields.
    """

    def __init__(self, enum_cls, default=None, alias=None, materialized=None, readonly=None, codec=None):
        self.enum_cls = enum_cls
        if default is None:
            default = list(enum_cls)[0]
        super().__init__(default, alias, materialized, readonly, codec)

    def to_python(self, value, timezone_in_use):
        if isinstance(value, self.enum_cls):
            return value
        try:
            if isinstance(value, str):
                try:
                    return self.enum_cls[value]
                except Exception:
                    return self.enum_cls(value)
            if isinstance(value, bytes):
                decoded = value.decode("utf-8")
                try:
                    return self.enum_cls[decoded]
                except Exception:
                    return self.enum_cls(decoded)
            if isinstance(value, int):
                return self.enum_cls(value)
        except (KeyError, ValueError):
            pass
        raise ValueError("Invalid value for %s: %r" % (self.enum_cls.__name__, value))

    def to_db_string(self, value, quote=True):
        return escape(value.name, quote)

    def get_db_type_args(self):
        return ["%s = %d" % (escape(item.name), item.value) for item in self.enum_cls]

    @classmethod
    def create_ad_hoc_field(cls, db_type):
        """
        Give an SQL column description such as "Enum8('apple' = 1, 'banana' = 2, 'orange' = 3)"
        this method returns a matching enum field. Raises `NotImplementedError` if a label cannot be the name of a
        Python enum member (e.g. an empty string).
        """
        members = {unescape_quoted(label): int(value) for label, value in _ENUM_MEMBER.findall(db_type)}
        enum_cls = _create_ad_hoc_enum(members)
        if enum_cls is None:
            invalid = [label for label, value in members.items() if _create_ad_hoc_enum({label: value}) is None]
            raise NotImplementedError(
                "Enum labels %s cannot be represented by a Python Enum. Use select_rows to read them as strings"
                % comma_join(map(repr, invalid))
            )
        field_class = Enum8Field if db_type.startswith("Enum8") else Enum16Field
        return field_class(enum_cls)


class Enum8Field(BaseEnumField):
    db_type = "Enum8"


class Enum16Field(BaseEnumField):
    db_type = "Enum16"


class ArrayField(Field):
    class_default = []

    def __init__(self, inner_field, default=None, alias=None, materialized=None, readonly=None, codec=None):
        assert isinstance(inner_field, Field), "The first argument of ArrayField must be a Field instance"
        assert not isinstance(inner_field, ArrayField), "Multidimensional array fields are not supported by the ORM"
        self.inner_field = inner_field
        super().__init__(default, alias, materialized, readonly, codec)

    def to_python(self, value, timezone_in_use):
        if isinstance(value, str):
            value = parse_array(value)
        elif isinstance(value, bytes):
            value = parse_array(value.decode("utf-8"))
        elif not isinstance(value, (list, tuple)):
            raise ValueError("ArrayField expects list or tuple, not %s" % type(value))
        return [self.inner_field.to_python(v, timezone_in_use) for v in value]

    def validate(self, value):
        for v in value:
            self.inner_field.validate(v)

    def to_db_string(self, value, quote=True):
        # The same text is used in SQL, TSV and query parameters: elements are always quoted, since arrays are not
        # escaped for TSV, and NULLs are written as the NULL keyword (rather than \N)
        items = [self.inner_field.to_db_string(v, quote=True) for v in value]
        return "[" + comma_join("NULL" if item == "\\N" else item for item in items) + "]"

    def _param_type(self):
        inner_type = self.inner_field._param_type()
        if self.inner_field._is_nullable():
            inner_type = "Nullable(%s)" % inner_type
        return "Array(%s)" % inner_type

    def _get_sql(self, with_default_expression, capabilities):
        sql = "Array(%s)" % self.inner_field._get_sql(False, capabilities)
        if with_default_expression and self.codec and capabilities and capabilities.has_codec_support:
            sql += " CODEC(%s)" % self.codec
        return sql


class TupleField(Field):
    """
    A `Tuple` column. `inner_fields` lists the fields of the elements, or `(name, field)` pairs for a named tuple
    (e.g. `Tuple(a UInt8, b String)`). Values are Python tuples, like in `clickhouse_driver`; named tuples can also
    be assigned a dict of the elements by name. The default is a tuple of the elements' defaults.
    """

    def __init__(self, inner_fields, default=None, alias=None, materialized=None, readonly=None, codec=None):
        inner_fields = list(inner_fields)
        named = [isinstance(item, tuple) for item in inner_fields]
        assert all(named) or not any(named), "Either all or none of the elements of TupleField must be named"
        if any(named):
            self.names = [name for name, _ in inner_fields]
            inner_fields = [field for _, field in inner_fields]
            assert all(isinstance(name, str) and name for name in self.names), "Tuple element names must be strings"
            assert len(set(self.names)) == len(self.names), "Tuple element names must be unique"
        else:
            self.names = None
        assert all(isinstance(field, Field) for field in inner_fields), (
            "The first argument of TupleField must be a list of Field instances or (name, Field) pairs"
        )
        self.inner_fields = inner_fields
        self.class_default = tuple(field.default for field in inner_fields)
        super().__init__(default, alias, materialized, readonly, codec)

    def to_python(self, value, timezone_in_use):
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        if isinstance(value, str):
            if not value.startswith("("):
                raise ValueError("Invalid value for TupleField: %r" % value)
            value = parse_array(value)
        elif isinstance(value, dict) and self.names is not None:
            if set(value) != set(self.names):
                raise ValueError("TupleField expects a dict with the keys %s, not %s" % (self.names, list(value)))
            value = [value[name] for name in self.names]
        elif not isinstance(value, (list, tuple)):
            raise ValueError("TupleField expects a tuple or list, not %s" % type(value))
        if len(value) != len(self.inner_fields):
            raise ValueError("TupleField expects %d elements, not %d" % (len(self.inner_fields), len(value)))
        return tuple(field.to_python(v, timezone_in_use) for field, v in zip(self.inner_fields, value))

    def validate(self, value):
        for field, v in zip(self.inner_fields, value):
            field.validate(v)

    def to_db_string(self, value, quote=True):
        # Like arrays, the same text is used in SQL, TSV and query parameters. A trailing comma makes single-element
        # tuples valid in SQL, where "(1)" is not a tuple
        items = [field.to_db_string(v, quote=True) for field, v in zip(self.inner_fields, value)]
        text = ",".join("NULL" if item == "\\N" else item for item in items)
        return "(%s,)" % text if len(items) == 1 else "(%s)" % text

    def _element_types(self, types):
        if self.names is None:
            return types
        return ["%s %s" % (_tuple_element_name(name), db_type) for name, db_type in zip(self.names, types)]

    def _param_type(self):
        types = []
        for field in self.inner_fields:
            inner_type = field._param_type()
            types.append("Nullable(%s)" % inner_type if field._is_nullable() else inner_type)
        return "Tuple(%s)" % comma_join(self._element_types(types))

    def _get_sql(self, with_default_expression, capabilities):
        types = [field._get_sql(False, capabilities) for field in self.inner_fields]
        sql = "Tuple(%s)" % comma_join(self._element_types(types))
        if with_default_expression:
            sql += self._extra_params(capabilities)
        return sql


def _tuple_element_name(name):
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return "`%s`" % name.replace("\\", "\\\\").replace("`", "\\`")


class UUIDField(Field):
    class_default = UUID(int=0)
    db_type = "UUID"

    def to_python(self, value, timezone_in_use):
        if isinstance(value, UUID):
            return value
        elif isinstance(value, bytes):
            return UUID(bytes=value)
        elif isinstance(value, str):
            return UUID(value)
        elif isinstance(value, int):
            return UUID(int=value)
        elif isinstance(value, tuple):
            return UUID(fields=value)
        else:
            raise ValueError("Invalid value for UUIDField: %r" % value)

    def to_db_string(self, value, quote=True):
        return escape(str(value), quote)


class IPv4Field(Field):
    class_default = 0
    db_type = "IPv4"

    def to_python(self, value, timezone_in_use):
        if isinstance(value, IPv4Address):
            return value
        elif isinstance(value, (bytes, str, int)):
            return IPv4Address(value)
        else:
            raise ValueError("Invalid value for IPv4Address: %r" % value)

    def to_db_string(self, value, quote=True):
        return escape(str(value), quote)


class IPv6Field(Field):
    class_default = 0
    db_type = "IPv6"

    def to_python(self, value, timezone_in_use):
        if isinstance(value, IPv6Address):
            return value
        elif isinstance(value, (bytes, str, int)):
            return IPv6Address(value)
        else:
            raise ValueError("Invalid value for IPv6Address: %r" % value)

    def to_db_string(self, value, quote=True):
        return escape(str(value), quote)


class NullableField(Field):
    class_default = None

    def __init__(self, inner_field, default=None, alias=None, materialized=None, extra_null_values=None, codec=None):
        assert isinstance(inner_field, Field), (
            f"The first argument of NullableField must be a Field instance. Not: {inner_field}"
        )
        self.inner_field = inner_field
        self._null_values = [None]
        if extra_null_values:
            self._null_values.extend(extra_null_values)
        super().__init__(default, alias, materialized, readonly=None, codec=codec)

    def to_python(self, value, timezone_in_use):
        if value == "\\N" or value in self._null_values:
            return None
        return self.inner_field.to_python(value, timezone_in_use)

    def validate(self, value):
        value in self._null_values or self.inner_field.validate(value)

    def to_db_string(self, value, quote=True):
        if value in self._null_values:
            return "\\N"
        return self.inner_field.to_db_string(value, quote=quote)

    def _is_nullable(self):
        return True

    def _param_type(self):
        # NULL values are never bound as parameters, so the inner type suffices
        return self.inner_field._param_type()

    def _get_sql(self, with_default_expression, capabilities):
        sql = "Nullable(%s)" % self.inner_field._get_sql(False, capabilities)
        if with_default_expression:
            sql += self._extra_params(capabilities)
        return sql


class LowCardinalityField(Field):
    def __init__(self, inner_field, default=None, alias=None, materialized=None, readonly=None, codec=None):
        assert isinstance(inner_field, Field), (
            f"The first argument of LowCardinalityField must be a Field instance. Not: {inner_field}"
        )
        assert not isinstance(inner_field, LowCardinalityField), (
            "LowCardinality inner fields are not supported by the ORM"
        )
        assert not isinstance(inner_field, ArrayField), (
            "Array field inside LowCardinality are not supported by the ORM. Use Array(LowCardinality) instead"
        )
        self.inner_field = inner_field
        self.class_default = self.inner_field.class_default
        super().__init__(default, alias, materialized, readonly, codec)

    def to_python(self, value, timezone_in_use):
        return self.inner_field.to_python(value, timezone_in_use)

    def validate(self, value):
        self.inner_field.validate(value)

    def to_db_string(self, value, quote=True):
        return self.inner_field.to_db_string(value, quote=quote)

    def _is_nullable(self):
        return self.inner_field._is_nullable()

    def _param_type(self):
        return self.inner_field._param_type()

    def _get_sql(self, with_default_expression, capabilities):
        if capabilities and capabilities.has_low_cardinality_support:
            sql = "LowCardinality(%s)" % self.inner_field._get_sql(False, None)
        else:
            sql = self.inner_field._get_sql(False, None)
            logger.warning(
                f"LowCardinalityField not supported on clickhouse-server version < 19.0 using {self.inner_field.__class__.__name__} as fallback"
            )
        if with_default_expression:
            sql += self._extra_params(capabilities)
        return sql


# Expose only relevant classes in import *
__all__ = get_subclass_names(locals(), Field)
