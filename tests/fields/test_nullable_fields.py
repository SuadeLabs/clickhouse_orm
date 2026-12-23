from __future__ import annotations

import unittest
from datetime import date, datetime

import pytz

from clickhouse_orm.database import Database
from clickhouse_orm.engines import MergeTree
from clickhouse_orm.fields import (
    ArrayField,
    BaseFloatField,
    BaseIntField,
    DateField,
    DateTimeField,
    Float32Field,
    Float64Field,
    Int8Field,
    Int16Field,
    Int32Field,
    Int64Field,
    LowCardinalityField,
    NullableField,
    StringField,
    UInt8Field,
    UInt16Field,
    UInt32Field,
    UInt64Field,
)
from clickhouse_orm.models import Model
from clickhouse_orm.utils import comma_join, unescape


class NullableFieldsTest(unittest.TestCase):
    def setUp(self):
        self.database = Database("test-db", log_statements=True)
        self.database.create_table(ModelWithNullable)

    def tearDown(self):
        self.database.drop_database()

    def test_nullable_datetime_field(self):
        f = NullableField(DateTimeField())
        epoch = datetime(1970, 1, 1, tzinfo=pytz.utc)
        # Valid values
        for value in (
            date(1970, 1, 1),
            datetime(1970, 1, 1),
            epoch,
            epoch.astimezone(pytz.timezone("US/Eastern")),
            epoch.astimezone(pytz.timezone("Asia/Jerusalem")),
            "1970-01-01 00:00:00",
            "1970-01-17 00:00:17",
            "0000-00-00 00:00:00",
            0,
            None,
        ):
            dt = f.to_python(value, pytz.utc)
            if value is None:
                self.assertIsNone(dt)
            else:
                self.assertIsInstance(dt, datetime)
            # Verify that conversion to and from db string does not change value
            dt2 = f.to_python(unescape(f.to_db_string(dt, quote=False)), pytz.utc)
            self.assertEqual(dt, dt2)
        # Invalid values
        for value in ("nope", "21/7/1999", 0.5, "\\N"):
            with self.assertRaises(ValueError):
                f.to_python(value, pytz.utc)

    def test_nullable_uint8_field(self):
        f = NullableField(UInt8Field())
        # Valid values
        for value in (17, "17", 17.0, None):
            python_value = f.to_python(value, pytz.utc)
            if value is None:
                self.assertIsNone(python_value)
                self.assertEqual("\\N", f.to_db_string(python_value))
            else:
                self.assertEqual(python_value, 17)

        # Invalid values
        for value in ("nope", date.today(), "\\N"):
            with self.assertRaises(ValueError):
                f.to_python(value, pytz.utc)

    def test_nullable_string_field(self):
        f = NullableField(StringField())
        # Valid values
        for value in ("\\\\N", "N", "some text", "\\N", None):
            python_value = f.to_python(value, pytz.utc)
            self.assertEqual(python_value, value)
            self.assertEqual(unescape(f.to_db_string(python_value, quote=False)), value)

    def test_isinstance(self):
        for field in (StringField, UInt8Field, Float32Field, DateTimeField):
            f = NullableField(field())
            self.assertTrue(f.isinstance(field))
            self.assertTrue(f.isinstance(NullableField))
        for field in (
            Int8Field,
            Int16Field,
            Int32Field,
            Int64Field,
            UInt8Field,
            UInt16Field,
            UInt32Field,
            UInt64Field,
        ):
            f = NullableField(field())
            self.assertTrue(f.isinstance(BaseIntField))
        for field in (Float32Field, Float64Field):
            f = NullableField(field())
            self.assertTrue(f.isinstance(BaseFloatField))
        f = NullableField(NullableField(UInt32Field()))
        self.assertTrue(f.isinstance(BaseIntField))
        self.assertTrue(f.isinstance(NullableField))
        self.assertFalse(f.isinstance(BaseFloatField))

    def _insert_sample_data(self):
        dt = date(1970, 1, 1)
        self.database.insert(
            [
                ModelWithNullable(date_field="2016-08-30", null_str="", null_int=42, null_date=dt),
                ModelWithNullable(
                    date_field="2016-08-30",
                    null_str="nothing",
                    null_int=None,
                    null_date=None,
                ),
                ModelWithNullable(date_field="2016-08-31", null_str=None, null_int=42, null_date=dt),
                ModelWithNullable(
                    date_field="2016-08-31",
                    null_str=None,
                    null_int=None,
                    null_date=None,
                    null_default=None,
                ),
            ]
        )

    def _assert_sample_data(self, results):
        for r in results:
            print(r.to_dict())
        dt = date(1970, 1, 1)
        self.assertEqual(len(results), 4)
        self.assertIsNone(results[0].null_str)
        self.assertEqual(results[0].null_int, 42)
        self.assertEqual(results[0].null_default, 7)
        self.assertEqual(results[0].null_alias, 21)
        self.assertEqual(results[0].null_materialized, 420)
        self.assertEqual(results[0].null_date, dt)
        self.assertIsNone(results[1].null_date)
        self.assertEqual(results[1].null_str, "nothing")
        self.assertIsNone(results[1].null_date)
        self.assertIsNone(results[2].null_str)
        self.assertEqual(results[2].null_date, dt)
        self.assertEqual(results[2].null_int, 42)
        self.assertEqual(results[2].null_default, 7)
        self.assertEqual(results[2].null_alias, 21)
        self.assertEqual(results[0].null_materialized, 420)
        self.assertIsNone(results[3].null_int)
        self.assertIsNone(results[3].null_default)
        self.assertIsNone(results[3].null_alias)
        self.assertIsNone(results[3].null_materialized)
        self.assertIsNone(results[3].null_str)
        self.assertIsNone(results[3].null_date)

    def test_insert_and_select(self):
        self._insert_sample_data()
        fields = comma_join(ModelWithNullable.fields().keys())
        query = "SELECT %s from $table ORDER BY date_field" % fields
        results = list(self.database.select(query, ModelWithNullable))
        self._assert_sample_data(results)

    def test_ad_hoc_model(self):
        self._insert_sample_data()
        fields = comma_join(ModelWithNullable.fields().keys())
        query = "SELECT %s from $db.modelwithnullable ORDER BY date_field" % fields
        results = list(self.database.select(query))
        self._assert_sample_data(results)

    def test_null_marker_text_is_not_null(self):
        r"""The text `\N` is how NULL is written in TSV, but as a value it is an ordinary string."""
        self.database.create_table(ModelWithNullableStrings)
        text = {"id": 1, "string": "\\N", "low_cardinality": "\\N", "array": ["\\N", None]}
        null = {"id": 2, "string": None, "low_cardinality": None, "array": [None]}
        self.database.insert([ModelWithNullableStrings(**text), ModelWithNullableStrings(**null)])

        query = "SELECT * FROM $db.modelwithnullablestrings ORDER BY id"
        for model_class in (ModelWithNullableStrings, None):
            with self.subTest(model_class=model_class):
                self.assertEqual([row.to_dict() for row in self.database.select(query, model_class)], [text, null])
        self.assertEqual(list(self.database.select_rows(query)), [tuple(text.values()), tuple(null.values())])

        queryset = ModelWithNullableStrings.objects_in(self.database)
        for qs in (queryset, queryset.parameterized()):
            for name in ("string", "low_cardinality"):
                with self.subTest(name=name, parameterized=qs is not queryset):
                    self.assertEqual([row.id for row in qs.filter(**{name: "\\N"})], [1])
                    self.assertEqual([row.id for row in qs.filter(**{name + "__in": ["\\N"]})], [1])
                    self.assertEqual([row.id for row in qs.filter(**{name + "__ne": "\\N"})], [])
                    self.assertEqual([row.id for row in qs.filter(**{name: None})], [2])
                    self.assertEqual([row.id for row in qs.filter(**{name + "__ne": None})], [1])


class ModelWithNullableStrings(Model):
    id = UInt8Field()
    string = NullableField(StringField())
    low_cardinality = LowCardinalityField(NullableField(StringField()))
    array = ArrayField(NullableField(StringField()))

    engine = MergeTree(order_by=("id",), partition_key=("id",))


class ModelWithNullable(Model):
    date_field = DateField()
    null_str = NullableField(StringField(), extra_null_values={""})
    null_int = NullableField(Int32Field())
    null_date = NullableField(DateField())
    null_default = NullableField(Int32Field(), default=7)
    null_alias = NullableField(Int32Field(), alias="null_int/2")
    null_materialized = NullableField(Int32Field(), alias="null_int*10")

    engine = MergeTree("date_field", ("date_field",))
