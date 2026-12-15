"""IO-977 adds Itäkeskus entries to the Talpa project menus."""

import importlib

from django.apps import apps as django_apps
from django.test import TestCase

from infraohjelmointi_api.models import TalpaProjectNumberRange, TalpaProjectType
from infraohjelmointi_api.serializers.TalpaProjectOpeningSerializer import (
    TalpaProjectNumberRangeSerializer,
)

menu_migration = importlib.import_module(
    "infraohjelmointi_api.migrations.0130_add_itakeskus_talpa_menu_items"
)


class ItakeskusTalpaMenuTests(TestCase):
    def test_preconstruction_ranges_are_grouped_under_itakeskus(self):
        ranges = TalpaProjectNumberRange.objects.filter(
            projectTypePrefix="2814E",
            budgetAccount="8 08 01 12",
        )
        by_unit = {item.unit: item for item in ranges}

        self.assertEqual(
            set(by_unit),
            {"Tontit", "Mao", "Geo", "Toiminnanohjaus", "Tilat"},
        )
        self.assertEqual(by_unit["Tontit"].rangeStart, "2814E60051")
        self.assertEqual(by_unit["Tontit"].rangeEnd, "2814E60199")
        self.assertEqual(by_unit["Mao"].rangeStart, "2814E60200")
        self.assertEqual(by_unit["Mao"].rangeEnd, "2814E60299")
        self.assertEqual(by_unit["Geo"].rangeStart, "2814E60300")
        self.assertEqual(by_unit["Geo"].rangeEnd, "2814E60699")
        self.assertEqual(by_unit["Toiminnanohjaus"].rangeStart, "2814E60700")
        self.assertEqual(by_unit["Tilat"].rangeEnd, "2814E60999")
        self.assertTrue(
            all(item.groupLabel == "8 08 01 12 Itäkeskus esirakentaminen" for item in ranges)
        )
        self.assertEqual(
            TalpaProjectNumberRangeSerializer(by_unit["Tilat"]).data["displayName"],
            "Tilat / 2814E60900 - 2814E60999",
        )

    def test_investment_ranges_use_the_itakeskus_labels(self):
        streets = TalpaProjectNumberRange.objects.get(
            projectTypePrefix="2814I",
            budgetAccount="8 08 02 12",
        )
        parks = TalpaProjectNumberRange.objects.get(
            projectTypePrefix="2814I",
            budgetAccount="8 08 03 12",
        )

        self.assertEqual(streets.groupLabel, "8 08 02 12 Itäkeskus")
        self.assertEqual(streets.rangeStart, "2814I21701")
        self.assertEqual(streets.rangeEnd, "2814I21800")
        self.assertEqual(
            TalpaProjectNumberRangeSerializer(streets).data["displayName"],
            "Itäkeskus, kadut, projektialueet / 2814I21701 - 2814I21800",
        )
        self.assertEqual(parks.groupLabel, "8 08 03 12 Itäkeskus")
        self.assertEqual(parks.rangeStart, "2814I21801")
        self.assertEqual(parks.rangeEnd, "2814I21900")
        self.assertEqual(
            TalpaProjectNumberRangeSerializer(parks).data["displayName"],
            "Itäkeskus, puistot ja liikunta-alueet, projektialueet / 2814I21801 - 2814I21900",
        )

    def test_red_marked_lajit_and_priorities(self):
        streets = TalpaProjectType.objects.get(code="41", priority=None)
        self.assertEqual(streets.name, "41 Itäkeskus")
        self.assertEqual(streets.category, "Projektialueiden Kadut")
        street_priority = TalpaProjectType.objects.get(code="41", priority="A")
        self.assertEqual(street_priority.name, "41 Kadut")
        self.assertEqual(street_priority.description, "Kadut")

        parks = TalpaProjectType.objects.get(code="40", priority=None)
        self.assertEqual(parks.category, "Projektialueiden Puistot")
        self.assertEqual(
            set(
                TalpaProjectType.objects.filter(code="40", priority__isnull=False).values_list(
                    "priority", "description"
                )
            ),
            {("A", "Itäkeskuksen puistot"), ("B", "Itäkeskuksen liikunta-alueet")},
        )

        preconstruction = TalpaProjectType.objects.get(code="25", priority="T")
        self.assertEqual(preconstruction.description, "Itäkeskus")
        self.assertEqual(
            TalpaProjectType.objects.get(code="25", priority=None).name,
            "25 Projektialueiden esirakentaminen",
        )

        for code, description in [
            ("14", "Kamppi-Töölönlahti -alueen puistot"),
            ("15", "Länsisataman puistot"),
            ("16", "Kalasataman puistot"),
            ("17", "Kruunuvuorenrannan puistot"),
            ("18", "Pasilan puistot"),
            ("19", "Kuninkaantammen puistot"),
        ]:
            priority = TalpaProjectType.objects.get(code=code, priority="A")
            self.assertEqual(priority.description, description)

    def test_reverse_keeps_priorities_on_existing_lajit(self):
        menu_migration.remove_itakeskus_talpa_menu_items(django_apps, None)

        self.assertFalse(TalpaProjectType.objects.filter(code__in=["40", "41"]).exists())
        self.assertFalse(
            TalpaProjectNumberRange.objects.filter(budgetAccount="8 08 01 12").exists()
        )
        self.assertTrue(TalpaProjectType.objects.filter(code="16", priority="A").exists())
        self.assertTrue(TalpaProjectType.objects.filter(code="25", priority="T").exists())
        self.assertTrue(TalpaProjectType.objects.filter(code="14", priority=None).exists())

    def test_adding_the_menu_items_again_does_not_duplicate_them(self):
        before_ranges = TalpaProjectNumberRange.objects.count()
        before_types = TalpaProjectType.objects.count()

        menu_migration.add_itakeskus_talpa_menu_items(django_apps, None)

        self.assertEqual(TalpaProjectNumberRange.objects.count(), before_ranges)
        self.assertEqual(TalpaProjectType.objects.count(), before_types)
