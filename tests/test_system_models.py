from __future__ import annotations

import os
import unittest
from datetime import date
from unittest import mock

from clickhouse_orm.database import Database, DatabaseException
from clickhouse_orm.engines import MergeTree
from clickhouse_orm.fields import DateField, StringField, UInt32Field
from clickhouse_orm.models import Model
from clickhouse_orm.system_models import SystemPart


class SystemTest(unittest.TestCase):
    def setUp(self):
        self.database = Database("test-db", log_statements=True)

    def tearDown(self):
        self.database.drop_database()

    def test_insert_system(self):
        m = SystemPart()
        with self.assertRaises(DatabaseException):
            self.database.insert([m])

    def test_create_readonly_table(self):
        with self.assertRaises(DatabaseException):
            self.database.create_table(SystemTestModel)

    def test_drop_readonly_table(self):
        with self.assertRaises(DatabaseException):
            self.database.drop_table(SystemTestModel)


class SystemPartTest(unittest.TestCase):
    BACKUP_DIRS = ["/var/lib/clickhouse/shadow", "/opt/clickhouse/shadow/"]

    def setUp(self):
        self.database = Database("test-db", log_statements=True)
        self.database.create_table(SomeTestTable)
        self.database.create_table(CustomPartitionedTable)
        self.database.insert([SomeTestTable(date_field=date.today())])
        self.database.insert([CustomPartitionedTable(date_field=date.today(), group_field=13)])

    def tearDown(self):
        self.database.drop_database()

    def _get_backups(self):
        for dir in self.BACKUP_DIRS:
            if os.path.exists(dir):
                _, dirnames, _ = next(os.walk(dir))
                return dirnames
        raise unittest.SkipTest("Cannot find backups dir")

    def test_is_read_only(self):
        self.assertTrue(SystemPart.is_read_only())

    def test_is_system_model(self):
        self.assertTrue(SystemPart.is_system_model())

    def test_get_all(self):
        parts = SystemPart.get(self.database)
        self.assertEqual(len(list(parts)), 2)

    def test_get_active(self):
        parts = list(SystemPart.get_active(self.database))
        self.assertEqual(len(parts), 2)
        parts[0].detach()
        parts = list(SystemPart.get_active(self.database))
        self.assertEqual(len(parts), 1)

    def test_get_conditions(self):
        parts = list(SystemPart.get(self.database, conditions="table='sometesttable'"))
        self.assertEqual(len(parts), 1)
        parts = list(SystemPart.get(self.database, conditions="table='custompartitionedtable'"))
        self.assertEqual(len(parts), 1)
        parts = list(SystemPart.get(self.database, conditions="table='invalidtable'"))
        self.assertEqual(len(parts), 0)

    def test_attach_detach(self):
        parts = list(SystemPart.get_active(self.database))
        self.assertEqual(len(parts), 2)
        for p in parts:
            p.detach()
        self.assertEqual(len(list(SystemPart.get_active(self.database))), 0)
        for p in parts:
            p.attach()
        self.assertEqual(len(list(SystemPart.get_active(self.database))), 2)

    def test_drop(self):
        parts = list(SystemPart.get_active(self.database))
        for p in parts:
            p.drop()
        self.assertEqual(len(list(SystemPart.get_active(self.database))), 0)

    def test_freeze(self):
        parts = list(SystemPart.get(self.database))
        # There can be other backups in the folder
        prev_backups = set(self._get_backups())
        for p in parts:
            p.freeze()
        backups = set(self._get_backups())
        self.assertEqual(len(backups), len(prev_backups) + 2)

    def test_fetch(self):
        # TODO Not tested, as I have no replication set
        pass

    def test_fetch_sql(self):
        part = SystemPart(table="t", partition="ALL", partition_id="abc")
        part.set_database(self.database)
        with mock.patch.object(self.database, "raw") as raw:
            part.fetch("/clickhouse/it's")
        self.assertEqual(
            raw.call_args.args[0],
            "ALTER TABLE `test-db`.`t` FETCH PARTITION ID 'abc' FROM '/clickhouse/it\\'s'",
        )

    def test_query(self):
        SystemPart.objects_in(self.database).count()
        list(SystemPart.objects_in(self.database).filter(table="sometesttable"))


class SingleColumnPartitionTest(unittest.TestCase):
    TENANTS = ("ALL", "acme", "'acme'", "it's")

    def setUp(self):
        self.database = Database("test-db", log_statements=True)
        self.addCleanup(self.database.drop_database)

    def _tenants(self):
        return {row.tenant for row in TenantTable.objects_in(self.database)}

    def _get_part(self, partition):
        return next(p for p in SystemPart.get_active(self.database) if p.partition == partition)

    def test_string_partitions(self):
        self.database.create_table(TenantTable)
        self.database.insert([TenantTable(tenant=tenant) for tenant in self.TENANTS])
        remaining = set(self.TENANTS)
        for tenant in self.TENANTS:
            with self.subTest(tenant=tenant):
                part = self._get_part(tenant)
                part.detach()
                self.assertEqual(self._tenants(), remaining - {tenant})
                part.attach()
                self.assertEqual(self._tenants(), remaining)
                part.drop()
                remaining.remove(tenant)
                self.assertEqual(self._tenants(), remaining)

    def test_date_partitions(self):
        self.database.create_table(DailyTable)
        self.database.insert([DailyTable(day=date(2026, 1, 1)), DailyTable(day=date(2026, 1, 2))])
        self._get_part("2026-01-01").drop()
        self.assertEqual([row.day for row in DailyTable.objects_in(self.database)], [date(2026, 1, 2)])


class SomeTestTable(Model):
    date_field = DateField()

    engine = MergeTree("date_field", ("date_field",))


class CustomPartitionedTable(Model):
    date_field = DateField()
    group_field = UInt32Field()

    engine = MergeTree(
        order_by=("date_field", "group_field"),
        partition_key=("toYYYYMM(date_field)", "group_field"),
    )


class TenantTable(Model):
    tenant = StringField()

    engine = MergeTree(order_by=("tenant",), partition_key=("tenant",))


class DailyTable(Model):
    day = DateField()

    engine = MergeTree(order_by=("day",), partition_key=("day",))


class SystemTestModel(Model):
    _system = True
