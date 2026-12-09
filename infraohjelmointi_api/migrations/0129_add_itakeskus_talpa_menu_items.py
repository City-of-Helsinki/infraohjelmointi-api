"""Add Itäkeskus choices to the Projektitiedot Talpaan menus (IO-977)."""

from django.db import migrations, models


UNIT_CHOICES = [
    ("Tontit", "Tontit - Plots"),
    ("Mao", "Mao - Land Use"),
    ("Geo", "Geo - Geotechnical"),
    ("Toiminnanohjaus", "Toiminnanohjaus - Operations management"),
    ("Tilat", "Tilat - Facilities"),
]

# IO-977 listed the street range as 2814I21801-2814I21800. That end is the
# number immediately before the parks range 2814I21801-2814I21900, and the
# parks block is 100 numbers wide, so the street block is the preceding
# 2814I21701-2814I21800.
NUMBER_RANGES = [
    {
        "projectTypePrefix": "2814E",
        "budgetAccount": "8 08 01 12",
        "budgetAccountNumber": "8080112",
        "area": "Itäkeskus esirakentaminen",
        "groupLabel": "8 08 01 12 Itäkeskus esirakentaminen",
        "unit": "Tontit",
        "rangeStart": "2814E60051",
        "rangeEnd": "2814E60699",
        "majorDistrictName": None,
    },
    {
        "projectTypePrefix": "2814E",
        "budgetAccount": "8 08 01 12",
        "budgetAccountNumber": "8080112",
        "area": "Itäkeskus esirakentaminen",
        "groupLabel": "8 08 01 12 Itäkeskus esirakentaminen",
        "unit": "Mao",
        "rangeStart": "2814E60051",
        "rangeEnd": "2814E60199",
        "majorDistrictName": None,
    },
    {
        "projectTypePrefix": "2814E",
        "budgetAccount": "8 08 01 12",
        "budgetAccountNumber": "8080112",
        "area": "Itäkeskus esirakentaminen",
        "groupLabel": "8 08 01 12 Itäkeskus esirakentaminen",
        "unit": "Geo",
        "rangeStart": "2814E60200",
        "rangeEnd": "2814E60299",
        "majorDistrictName": None,
    },
    {
        "projectTypePrefix": "2814E",
        "budgetAccount": "8 08 01 12",
        "budgetAccountNumber": "8080112",
        "area": "Itäkeskus esirakentaminen",
        "groupLabel": "8 08 01 12 Itäkeskus esirakentaminen",
        "unit": "Toiminnanohjaus",
        "rangeStart": "2814E60700",
        "rangeEnd": "2814E60899",
        "majorDistrictName": None,
    },
    {
        "projectTypePrefix": "2814E",
        "budgetAccount": "8 08 01 12",
        "budgetAccountNumber": "8080112",
        "area": "Itäkeskus esirakentaminen",
        "groupLabel": "8 08 01 12 Itäkeskus esirakentaminen",
        "unit": "Tilat",
        "rangeStart": "2814E60900",
        "rangeEnd": "2814E60999",
        "majorDistrictName": None,
    },
    {
        "projectTypePrefix": "2814I",
        "budgetAccount": "8 08 02 12",
        "budgetAccountNumber": "8080212",
        "area": None,
        "groupLabel": "8 08 02 12 Itäkeskus",
        "unit": None,
        "rangeStart": "2814I21701",
        "rangeEnd": "2814I21800",
        "majorDistrictName": "Itäkeskus, kadut, projektialueet",
    },
    {
        "projectTypePrefix": "2814I",
        "budgetAccount": "8 08 03 12",
        "budgetAccountNumber": "8080312",
        "area": None,
        "groupLabel": "8 08 03 12 Itäkeskus",
        "unit": None,
        "rangeStart": "2814I21801",
        "rangeEnd": "2814I21900",
        "majorDistrictName": "Itäkeskus, puistot ja liikunta-alueet, projektialueet",
    },
]

# Red rows in "SAP_Lajit ja prioriteetit 2026.xlsx".
# owns_base: the whole laji is new, so the base row belongs to this migration.
LAJIT = [
    {
        "number": 41,
        "base_name": "Itäkeskus",
        "category": "Projektialueiden Kadut",
        "owns_base": True,
        "priorities": [("A", "Kadut")],
    },
    {
        "number": 40,
        "base_name": "Itäkeskus",
        "category": "Projektialueiden Puistot",
        "owns_base": True,
        "priorities": [
            ("A", "Itäkeskuksen puistot"),
            ("B", "Itäkeskuksen liikunta-alueet"),
        ],
    },
    {
        "number": 25,
        "base_name": "Projektialueiden esirakentaminen",
        "category": "Esirakentaminen",
        "owns_base": False,
        "priorities": [("T", "Itäkeskus")],
    },
    {
        "number": 14,
        "base_name": "Kamppi-Töölönlahti",
        "category": "Projektialueiden Puistot",
        "owns_base": False,
        "priorities": [("A", "Kamppi-Töölönlahti -alueen puistot")],
    },
    {
        "number": 15,
        "base_name": "Länsisatama",
        "category": "Projektialueiden Puistot",
        "owns_base": False,
        "priorities": [("A", "Länsisataman puistot")],
    },
    {
        "number": 16,
        "base_name": "Kalasatama",
        "category": "Projektialueiden Puistot",
        "owns_base": False,
        "priorities": [("A", "Kalasataman puistot")],
    },
    {
        "number": 17,
        "base_name": "Kruunuvuorenranta",
        "category": "Projektialueiden Puistot",
        "owns_base": False,
        "priorities": [("A", "Kruunuvuorenrannan puistot")],
    },
    {
        "number": 18,
        "base_name": "Pasila",
        "category": "Projektialueiden Puistot",
        "owns_base": False,
        "priorities": [("A", "Pasilan puistot")],
    },
    {
        "number": 19,
        "base_name": "Kuninkaankolmio",
        "category": "Projektialueiden Puistot",
        "owns_base": False,
        "priorities": [("A", "Kuninkaantammen puistot")],
    },
]


def _code_variants(number):
    raw = str(int(number))
    return [raw, raw.zfill(2)]


def _rows_for_laji(project_type, number):
    wanted = str(int(number))
    return [
        row
        for row in project_type.objects.filter(code__in=_code_variants(number))
        if (row.code or "").strip().isdigit() and str(int(row.code)) == wanted
    ]


def _prefixed(code, text):
    text = text.strip()
    if text.startswith(f"{code} "):
        return text
    return f"{code} {text}"


def _name_for(code, text, existing_rows):
    """Match the importer: prefix the laji id unless existing rows do not."""
    if existing_rows and not any((row.name or "").startswith(f"{code} ") for row in existing_rows):
        return text.strip()
    return _prefixed(code, text)


def _possible_names(variants, text):
    names = {text.strip()}
    for code in variants:
        names.add(_prefixed(code, text))
    return names


def add_itakeskus_talpa_menu_items(apps, schema_editor):
    project_range = apps.get_model("infraohjelmointi_api", "TalpaProjectNumberRange")
    project_type = apps.get_model("infraohjelmointi_api", "TalpaProjectType")

    for spec in NUMBER_RANGES:
        project_range.objects.get_or_create(
            projectTypePrefix=spec["projectTypePrefix"],
            rangeStart=spec["rangeStart"],
            rangeEnd=spec["rangeEnd"],
            defaults={
                "budgetAccount": spec["budgetAccount"],
                "budgetAccountNumber": spec["budgetAccountNumber"],
                "area": spec["area"],
                "groupLabel": spec["groupLabel"],
                "unit": spec["unit"],
                "majorDistrictName": spec["majorDistrictName"],
                "isActive": True,
            },
        )

    for spec in LAJIT:
        existing = _rows_for_laji(project_type, spec["number"])
        base = next((row for row in existing if row.priority is None), None)
        code = base.code if base else str(int(spec["number"]))
        category = base.category if base and base.category else spec["category"]
        sort_order = base.sortOrder if base else int(spec["number"])

        project_type.objects.get_or_create(
            code=code,
            priority=None,
            defaults={
                "name": _name_for(code, spec["base_name"], existing),
                "category": category,
                "sortOrder": sort_order,
                "isActive": True,
            },
        )

        for letter, text in spec["priorities"]:
            project_type.objects.get_or_create(
                code=code,
                priority=letter,
                defaults={
                    "name": _name_for(code, text, existing),
                    "description": text.strip(),
                    "category": category,
                    "sortOrder": sort_order,
                    "isActive": True,
                },
            )


def remove_itakeskus_talpa_menu_items(apps, schema_editor):
    project_range = apps.get_model("infraohjelmointi_api", "TalpaProjectNumberRange")
    project_type = apps.get_model("infraohjelmointi_api", "TalpaProjectType")

    for spec in NUMBER_RANGES:
        project_range.objects.filter(
            projectTypePrefix=spec["projectTypePrefix"],
            rangeStart=spec["rangeStart"],
            rangeEnd=spec["rangeEnd"],
        ).delete()

    for spec in LAJIT:
        # Lajit 14-19 and 25 already exist in production. Forward uses
        # get_or_create and does not record which priority rows it inserted,
        # so reversing those would delete priorities the importer stored.
        if not spec["owns_base"]:
            continue

        variants = _code_variants(spec["number"])
        for letter, text in spec["priorities"]:
            project_type.objects.filter(
                code__in=variants,
                priority=letter,
                name__in=_possible_names(variants, text),
            ).delete()
        project_type.objects.filter(
            code__in=variants,
            priority__isnull=True,
            name__in=_possible_names(variants, spec["base_name"]),
        ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("infraohjelmointi_api", "0128_add_pikku_huopalahti_subdivisions"),
    ]

    operations = [
        migrations.AlterField(
            model_name="talpaprojectnumberrange",
            name="unit",
            field=models.CharField(
                blank=True,
                choices=UNIT_CHOICES,
                max_length=50,
                null=True,
            ),
        ),
        migrations.AlterField(
            model_name="talpaprojectopening",
            name="unit",
            field=models.CharField(
                blank=True,
                choices=UNIT_CHOICES,
                max_length=50,
                null=True,
            ),
        ),
        migrations.RunPython(
            add_itakeskus_talpa_menu_items,
            remove_itakeskus_talpa_menu_items,
        ),
    ]
