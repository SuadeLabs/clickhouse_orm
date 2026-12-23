from __future__ import annotations

import unittest
from enum import Enum

from clickhouse_orm.database import Database
from clickhouse_orm.engines import Memory, MergeTree
from clickhouse_orm.fields import ArrayField, DateField, Enum8Field, Enum16Field
from clickhouse_orm.models import Model, ModelBase
from clickhouse_orm.utils import escape


class EnumFieldsTest(unittest.TestCase):
    def setUp(self):
        self.database = Database("test-db", log_statements=True)
        self.database.create_table(ModelWithEnum)
        self.database.create_table(ModelWithEnumArray)
        self.database.create_table(ModelWithHyphenatedEnum)

    def tearDown(self):
        self.database.drop_database()

    def test_insert_and_select(self):
        self.database.insert(
            [
                ModelWithEnum(date_field="2016-08-30", enum_field=Fruit.apple),
                ModelWithEnum(date_field="2016-08-31", enum_field=Fruit.orange),
                ModelWithEnum(date_field="2016-08-31", enum_field=Fruit.cherry),
            ]
        )
        query = "SELECT * from $table ORDER BY date_field"
        results = list(self.database.select(query, ModelWithEnum))
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0].enum_field, Fruit.apple)
        self.assertEqual(results[1].enum_field, Fruit.orange)
        self.assertEqual(results[2].enum_field, Fruit.cherry)

    def test_ad_hoc_model(self):
        self.database.insert(
            [
                ModelWithEnum(date_field="2016-08-30", enum_field=Fruit.apple),
                ModelWithEnum(date_field="2016-08-31", enum_field=Fruit.orange),
                ModelWithEnum(date_field="2016-08-31", enum_field=Fruit.cherry),
            ]
        )
        query = "SELECT * from $db.modelwithenum ORDER BY date_field"
        results = list(self.database.select(query))
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0].enum_field.name, Fruit.apple.name)
        self.assertEqual(results[0].enum_field.value, Fruit.apple.value)
        self.assertEqual(results[1].enum_field.name, Fruit.orange.name)
        self.assertEqual(results[1].enum_field.value, Fruit.orange.value)
        self.assertEqual(results[2].enum_field.name, Fruit.cherry.name)
        self.assertEqual(results[2].enum_field.value, Fruit.cherry.value)

    def test_conversion(self):
        self.assertEqual(ModelWithEnum(enum_field=3).enum_field, Fruit.orange)
        self.assertEqual(ModelWithEnum(enum_field=-7).enum_field, Fruit.cherry)
        self.assertEqual(ModelWithEnum(enum_field="apple").enum_field, Fruit.apple)
        self.assertEqual(ModelWithEnum(enum_field=Fruit.banana).enum_field, Fruit.banana)

    def test_assignment_error(self):
        for value in (0, 17, "pear", "", None, 99.9):
            with self.assertRaises(ValueError):
                ModelWithEnum(enum_field=value)

    def test_default_value(self):
        instance = ModelWithEnum()
        self.assertEqual(instance.enum_field, Fruit.apple)

    def test_enum_array(self):
        instance = ModelWithEnumArray(date_field="2016-08-30", enum_array=[Fruit.apple, Fruit.apple, Fruit.orange])
        self.database.insert([instance])
        query = "SELECT * from $table ORDER BY date_field"
        results = list(self.database.select(query, ModelWithEnumArray))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].enum_array, instance.enum_array)

    def test_hyphenated_labels(self):
        self.database.insert([ModelWithHyphenatedEnum(country=Country["US-WI"], countries=list(Country))])
        query = "SELECT country, countries FROM $db.modelwithhyphenatedenum"
        self.assertEqual(list(self.database.select_rows(query)), [("US-WI", ["US-CA", "US-WI"])])
        (row,) = self.database.select(query)
        self.assertEqual((row.country.name, row.country.value), ("US-WI", 2))
        self.assertEqual([item.name for item in row.countries], ["US-CA", "US-WI"])
        (row,) = self.database.select(query, ModelWithHyphenatedEnum)
        self.assertEqual((row.country, row.countries), (Country["US-WI"], list(Country)))


class AdHocEnumFieldTest(unittest.TestCase):
    def test_labels(self):
        labels = ["US-CA", "a.b", "x y", "é", "a'b", "a\\", "a,b", "a(b", "a\tb", "a\nb", "x' = 5, 'y", "name"]
        members = {label: value for value, label in enumerate(labels, -3)}
        db_type = "Enum16(%s)" % ", ".join("%s = %d" % (escape(label), value) for label, value in members.items())
        field = ModelBase.create_ad_hoc_field(db_type)
        self.assertIsInstance(field, Enum16Field)
        self.assertEqual({item.name: item.value for item in field.enum_cls}, members)

    def test_unrepresentable_labels(self):
        # Python either rejects these member names, or silently does not create a member
        for label in ("", "mro", "_x_", "__x__", "_ignore_", "_missing_"):
            with self.subTest(label=label), self.assertRaisesRegex(NotImplementedError, repr(label)):
                ModelBase.create_ad_hoc_field("Enum8('ok' = 1, '%s' = 2)" % label)


Fruit = Enum("Fruit", [("apple", 1), ("banana", 2), ("orange", 3), ("cherry", -7)])
Country = Enum("Country", {"US-CA": 1, "US-WI": 2})


class ModelWithEnum(Model):
    date_field = DateField()
    enum_field = Enum8Field(Fruit)

    engine = MergeTree("date_field", ("date_field",))


class ModelWithEnumArray(Model):
    date_field = DateField()
    enum_array = ArrayField(Enum16Field(Fruit))

    engine = MergeTree("date_field", ("date_field",))


class ModelWithHyphenatedEnum(Model):
    country = Enum16Field(Country)
    countries = ArrayField(Enum16Field(Country))

    engine = Memory()
