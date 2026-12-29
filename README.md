# Infraohjelmointi API

Backend repository for infraohjelmointi API service in City of Helsinki.

Instructions in this README.md assume that you know what **docker** and **docker-compose** are, and you already have both installed locally. Also you understand what **docker-compose up -d** means.
This helps to keep the README.md concise.

Technical documentation can be found from [Confluence](https://helsinkisolutionoffice.atlassian.net/wiki/spaces/IO/pages/7895089196/Tekninen+dokumentaatio).

**Table of Contents**

- [Ways of working](#ways-of-working)
- [Setting up local development environment with Docker](#setting-up-local-development-environment-with-docker)
- [Populate database](#populate-database)
- [Add or delete API token](#add-or-delete-api-token)
- [Managing project packages](#managing-project-packages)
- [Tests](#tests)
- [Caching](#caching)
- [Translation overrides](#translation-overrides)
- [External data sources](#external-data-sources)
- [Production release](#production-release)

## Ways of working

### Commits

To make our commits more informative those should be written in a format of Conventional Commits i.e. a suitable prefix should be added in the beginning
of every commit e.g. **feat:** built a notification or **refactor**:... etc. The Conventional Commits could be properly configured to the project in the future.

### Hotfixes

Hotfixes should be done by creating a hotfix branch out of main and then merge that to main and develop to avoid doing any rebases.

### Merges

The common way of merging branches is using normal merges i.e. not using squash merging unless there is a situation when squashing should be done.

## Setting up local development environment with Docker

In order to create placeholder for your own environment variables file, make a local `.env.template` copy:

```bash
cp .env.template .env
```

Then you can run docker image as detached mode with:

```bash
docker-compose up
```

- Access development server on [localhost:8000](http://localhost:8000)

- Login to admin interface with `admin` and 🥥 at [localhost:8000/admin](http://localhost:8000/admin)

- Done!

### What next?

TL;DR:
Execute all commands under [Populate database](#populate-database) to get all data in local environment.

## Populate database

Execute all commands under this title to get database fully functional.

### Hierarchy and project data

Project data and finances can be imported using excel files into the infra tool.

When importing, you need to run scripts in the container:

```bash
docker exec -it infraohjelmointi-api sh
```

Importing Location/Class hierarchy structure and Planning (TS) and Budget (TAE) files:

- Location/Class hierarchy structure

  ```bash
  ./import-excels.sh -c path/to/hierarchy.xlsx
  ```

- Planning and Budget files (e.g. in `Excels` folder):
  ```bash
  ./import-excels.sh -d path/to/Excels/
  ```

### Import project location options

Import project location options:

```bash
python manage.py locationimporter --file path/to/locationdata.xlsx
```

### Import programmers

Import programmer assignments from Excel file:

```bash
python manage.py programmerimporter --file path/to/programmers.xlsx
```

Or using the import script:

```bash
./import-excels.sh -p path/to/programmers.xlsx
```

Use `--dry-run` to preview changes before importing:

```bash
python manage.py programmerimporter --file path/to/programmers.xlsx --dry-run
```

### Import new persons

Import new person information into responsible persons list. The list can be found from project form:

```bash
python manage.py responsiblepersons --file path/to/filename.xlsx
```

### Import Talpa reference data

Import Talpa project number ranges, service classes, asset classes, and project types from Excel files.

**Recommended production import** (replaces old data completely):

```bash
docker exec infraohjelmointi-api python manage.py talpaimporter \
  --file "Projektin avauslomake Infra 27.10.2025.xlsx" \
  --clear-existing
```

This imports:

- **2814I ranges** (Infra Investment) from main file with budget codes and class hierarchy
- **2814E ranges** (Pre-Construction) from main file with unit values
- **Service classes** (Palveluluokat) from main file
- **Asset classes** (Käyttöomaisuusluokat) from main file
- **Project types** (Lajit & Prioriteetit) from main file

**Basic import without clearing** (merges with existing):

```bash
python manage.py talpaimporter --file "Projektin avauslomake Infra.xlsx"
```

**Preview changes before importing**:

```bash
python manage.py talpaimporter --file path/to/excel.xlsx --dry-run
```

**Additional options**:

- `--clear-existing` - Clear all existing Talpa reference data before importing
- `--skip-ranges` - Skip importing project number ranges
- `--skip-services` - Skip importing service classes
- `--skip-assets` - Skip importing asset classes
- `--skip-project-types` - Skip importing project types
- `--dry-run` - Preview changes without modifying database

**Notes**:

- Main file contains complete 2814I data with class hierarchy codes
- Re-import after deployment if model fields change (e.g., after migration 0088)

### Updates to database

These adds missing or modifies existing data.

Update projects' missing `projectDistrict_id` value with `infraohjelmointi_api_projectdistrict.id`:

```bash
psql $DATABASE_URL
\i update-districts.sql
```

Add phase indexes:

```bash
psql $DATABASE_URL
\i update-phase-indexes.sql
```

Update costForecast:

```bash
psql $DATABASE_URL
\i update-costForecast.sql
```

Add a new project type `preConstruction`:

```bash
psql $DATABASE_URL
\i update-projecttypes.sql
```

Add 'eri suurpiirejä' option:

```bash
python manage.py locationimporter --eri-suurpiirejä
```

Add 'eri kaupunginosia' option:

```bash
python manage.py locationimporter --eri-kaupunginosia
```

---

## Personal data retention

Personal data linked to a project (persons, the programmer link, handover contacts, task contacts, the names in project programme basic info and the Talpa project opening's responsible person) is due for removal five years after the project's warranty phase end (`estWarrantyPhaseEnd`), once the project is in the warranty (`warrantyPeriod`) or completed phase. Nothing is removed automatically.

- Admins see the due projects in the admin view (`GET /personal-data-retention/`) and confirm each removal (`POST /personal-data-retention/<project id>/confirm/`). The removal and its audit entry, which holds counts only, are committed together.
- The project's links to persons are removed. A person is anonymized (not deleted) only when they are already marked deleted in the person directory and no other record references them. Live persons stay as they are, so they remain selectable and are not re-created as duplicates.
- Programmer list entries (`ProjectProgrammer`) and their linked persons are kept: the list is the shared directory of programmers, so only the project's link to it is removed.
- Free-text fields (notes, programme texts and so on) are not scanned for names.

## Add or delete API token

The backend has own API for 3rd party use that can be used to fetch data.

More information can be found from [Technical documentation](https://helsinkisolutionoffice.atlassian.net/wiki/spaces/IO/pages/8705671316/Rajapinta).

Add new API token:

```bash
python manage.py generatetoken --name AppNameToken
```

This creates a new User which name is `--name` value.

Delete API token:

```bash
python manage.py generatetoken --name ExistingAPITokenName --deletetoken
```

### Project programme summary status

Internal project GET responses and the external `GET /api/projects/`,
`GET /api/projects/?class={id}`, and `GET /api/projects/{id}/` responses include
two read-only fields:

```json
{
  "projectProgrammeStatus": "IN_PROGRESS",
  "projectProgrammeStatusLabel": "aloitettu"
}
```

| Programme state                           | projectProgrammeStatus | projectProgrammeStatusLabel |
| ----------------------------------------- | ---------------------- | --------------------------- |
| No programme, or a brief draft            | `NOT_STARTED`          | ei aloitettu                |
| Complete (extensive) programme in `DRAFT` | `IN_PROGRESS`          | aloitettu                   |
| Either programme type marked `COMPLETE`   | `READY`                | valmis                      |

Reporting integrations should use the stable status code for logic and the label
for display. The field describes the current state, not completion history.
Reopening a ready extensive programme changes it to `IN_PROGRESS`; reopening a
ready brief programme changes it to `NOT_STARTED`. Switching an empty extensive
draft back to brief or deleting the programme also changes it to `NOT_STARTED`.
A legacy null `briefProjectProgramme` value is treated as brief. Completing an
individual section does not mark the project programme ready.

The summary is calculated from the current programme when the project is
serialized. No additional project database column is used, and API clients
cannot set the summary fields.

### Construction handover summary status

Internal project GET responses and external `GET /api/projects/`,
`GET /api/projects/?class={id}`, and `GET /api/projects/{id}/` include the
read-only fields `constructionHandoverStatus` and `constructionHandoverStatusLabel`.
Use the stable code for reporting logic and the Finnish label for display.

| Handover state                                                                               | Code          | Label        |
| -------------------------------------------------------------------------------------------- | ------------- | ------------ |
| No handover                                                                                  | `NOT_STARTED` | ei aloitettu |
| `DRAFT` or `SUBMITTED_TO_PROGRAMMER`                                                         | `STARTED`     | aloitettu    |
| `SUBMITTED_TO_CONSTRUCTION`, `PROJECT_MANAGER_NAMED`, or `MOVED_TO_CONSTRUCTION_PREPARATION` | `READY`       | valmis       |

The current active handover takes precedence over earlier handovers moved to
construction preparation. If no active handover exists, an earlier completed
handover yields `READY`. Returning a handover to draft can change the summary
back to `STARTED`. If multiple active handovers exist, the newest by creation
date and ID is used.

The summary is calculated from the current handover data when the project is
serialized.

## Managing project packages

- We use `pip` to manage python packages we need
- After adding a new package to requirements.txt file, compile it and re-build the Docker image so that the container would have access to the new package

  ```bash
  docker-compose up --build
  ```

## Tests

Tests are written for django management commands and the endpoints. They can be found in the following location:

```bash
infraohjelmointi_api/tests
```

Run the tests

```bash
python manage.py test
```

An optional verbosity parameter can be added to get a more descriptive view of the tests

```bash
python manage.py test -v 1/2/3
```

### Test coverage

The codebase should always have a test coverage % higher than 65%. It is usualy measured with SonarCloud in the PR pipeline, but if needed to get
the % locally, a report can be created with pytest-cov.

1. If not installed inside the container, you need to install pytest-django and pytest-cov

   ```bash
   pip install pytest-django
   pip install pytest-cov
   ```

2. Run
   ```bash
   pytest --cov=infraohjelmointi_api/
   ```
   to get the test coverage report from the whole project. You can also specify folders or files by changing the value given to `--cov=`

## Caching

The API uses Redis to cache expensive financial calculations. Caching is
optional: the application works without Redis but with slower response times for financial data.

### Local development

Redis runs automatically via docker-compose. No configuration needed.

### Production

Set the `REDIS_URL` environment variable in the Azure DevOps variable group:

```
REDIS_URL=redis://redis:6379/0
```

The Redis deployment is handled by the pipeline (`devops/redis-deployment.yml`).

### Behavior

- If Redis is unavailable, the application continues to work (graceful degradation)
- A circuit breaker disables cache operations after repeated failures to prevent cascading issues
- Cache is automatically re-enabled when Redis becomes available again

## Translation overrides

Run the database migrations before deploying this API. Deploy the updated admin
editor alongside it: new lookup codes become immutable even when created through
the existing lookup endpoints, so the old editor cannot rename those items.
Existing codes remain editable for compatibility; the new editor must not
change them. Existing duplicate codes are retained, but new active codes must
be unique within their list. Category codes containing `K5` must use
`K5.<number>`; the synthetic `K5` report group is not an item. Priority
levels are fixed and cannot be created, deleted, reordered, or renamed.

The endpoints use the normal API authentication. Application roles may read;
only members of the `sg_kymp_sso_io_admin` AD group may write. Supported
languages: `fi` and `sv` (ISO 639-1 Swedish; clients using another locale key,
such as the UI's `se`, must map it to `sv`). Each language has independent
overrides, resets and audit history; there is no cross-language fallback in the
API. No override responses are cached by the API.

- `GET /translation-overrides/?language=fi` (or `language=sv`) returns only
  active overrides for that language.
  Example: `{"listLabels":{"categories":{"<uuid>":"Label"}},"listDescriptions":{"priorities":{"<uuid>":"Description"}},"selectTooltips":{"category":[{"type":"paragraph","children":[{"type":"text","text":"Text"},{"type":"bold","text":"bold"}]}]}}`.
- `POST /translation-overrides/` saves a target, for example
  `{"language":"fi","target":{"targetType":"label","listType":"categories","itemId":"<uuid>"},"content":"Label"}`.
  Item types are `label` and `description`; descriptions are limited to
  `categories` and `priorities`. Tooltip targets use
  `{"targetType":"tooltip","name":"category"}` or `priority`. Tooltip content is
  an array of paragraphs with `text` or `bold` text segments, not HTML.
  Labels are limited to 500 characters, descriptions to 5000 and tooltip
  text to 10000. Clients must render all text literally, not as HTML or
  i18next interpolation/nesting expressions.
  Multiple targets can be saved atomically in one request:
  `{"overrides":[{"language":"fi","target":{...},"content":"Label"},{"language":"fi","target":{...},"content":"Description"}]}`
  The batch form returns a response array and accepts at most 50 overrides;
  a batch may mix `fi` and `sv` entries.
- Reset with the same target and `"reset":true`, omitting `content`. Blank
  content is not a reset. Missing/reset overrides use the bundled translation
  or, where none exists, the item's raw code.
- `POST /translation-overrides/items/` atomically creates a list item and its
  initial label: `{"language":"fi","listType":"categories","code":"K6","label":"Label"}`.
  The response contains `id`, `value`, `label`, `language` and `listType`.
  Its initial label is stored for the request's language only.
  This endpoint excludes priorities and person/programmer lists. The existing
  lookup-create endpoints remain available without an initial override.

The supported item list types are `categories`, `types`,
`constructionProcurementMethods`, `staraProcurementReasons`,
`projectQualityLevels`, `planningPhases`, `constructionPhases`,
`responsibleZones`, `budgetOverrunReasons`, and `priorities`. Priority
overrides only target existing `high`, `medium`, or `low` items. IDs must
refer to active items of the specified type; hidden preserved copies do not
inherit overrides. On actual ORM deletion the override and code lock are
removed in the deletion transaction; audit entries remain. An item marked
hidden is omitted from reads, but its code remains reserved until actual
deletion. Each save, reset and deletion cleanup appends
an audit event in the same transaction, recording the old/new content and
actor (the actor is null for non-request deletions or after user deletion).
Concurrent saves to a target are serialized; the last committed save wins.

## Audit logging

Changes to project cards (field edits, financial figure edits, and project
deletions) are recorded as audit log entries. Each event is written in two
places (dual-write):

- the local `AuditLog` table, served by the `/audit-logs/` endpoint (the IO-404
  admin UI)
- a `ResilientLogEntry` queue (from
  [django-resilient-logger](https://github.com/City-of-Helsinki/django-resilient-logger))
  that a Platta cron job ships to their Elastic Cloud audit index

### Local development

No configuration needed. Without the `AUDIT_LOG_ES_*` variables the Elastic
target is not registered, so entries simply queue locally in `ResilientLogEntry`
and are never shipped — this is expected and harmless.

### Production

The Elastic Cloud target is enabled by these variables (added to the Azure
DevOps pipeline by Platta's automation):

| Variable                | Notes                                          |
| ----------------------- | ---------------------------------------------- |
| `AUDIT_LOG_ENV`         | environment name, e.g. `production`            |
| `AUDIT_LOG_ES_URL`      | Elastic Cloud endpoint                         |
| `AUDIT_LOG_ES_INDEX`    | per-app, per-env index                         |
| `AUDIT_LOG_ES_USERNAME` | logger user                                    |
| `AUDIT_LOG_ES_PASSWORD` | from Azure Key Vault (`AUDIT-LOG-ES-PASSWORD`) |

The `X-Request-Id` request header is captured into each entry for traceability.

More documentation on [Confluence](https://helsinkisolutionoffice.atlassian.net/wiki/spaces/IO/pages/8131444804/Infraohjelmointi+API+-sovellus#Logitus).

## External data sources

Infra tool project data and financial data can be imported from external sources.

### SAP

To synchronize project data with SAP in local environment, VPN service provided by platta should be running.

Populate DB with SAP costs and commitments using management command:

```bash
python manage.py sapsynchronizer
```

All projects in DB will also be synced with SAP to update SAP costs and commitments at midnight through the CRON job and script:

```bash
./sync-from-sap.sh
```

The CRON job is added on both prod and dev environments.

More documentation on [Confluence](https://helsinkisolutionoffice.atlassian.net/wiki/spaces/IO/pages/8131444804/Infraohjelmointi+API+-sovellus#SAP-integraatio).

### ProjectWise

ProjectWise integration provides document management and project folder synchronization capabilities. The integration works in two directions:

After deploying the project folder link cache, run the following command once with
ProjectWise credentials configured:

```bash
python manage.py refresh_pw_folder_links
```

External project detail links are null until the cache is populated by this command
or an existing ProjectWise lookup. External project list responses always contain a
null `pwFolderLink`; neither external endpoint contacts ProjectWise. If a folder is
recreated, its link may remain stale until an existing lookup or a manual refresh
updates it. A changed or removed `hkrId` clears the stored identifier.

Existing post-commit project notifications perform a ProjectWise lookup for updated
projects with an `hkrId`. If the identifier changes, this lookup also updates the
cache in the database; it does not write when the cached value is unchanged.
Project saves use a conditional database expression to keep the identifier aligned
with `hkrId`. If a saved project's row has been deleted and Django falls back from
UPDATE to INSERT, that expression cannot be inserted and the save fails.

Run the command during a quiet period and rerun it if projects change while it is
running or it reports failures or conflicts. It is not a continuous synchronization
job.

1. **From ProjectWise to Infra Tool**:
   - Sync all projects in the database from ProjectWise:
     ```bash
     python manage.py projectimporter --sync-projects-from-pw
     ```
   - Sync a specific project by its PW ID:
     ```bash
     python manage.py projectimporter --sync-project-from-pw pw_id
     ```

2. **From Infra Tool to ProjectWise**:
   - Sync all projects in the database to ProjectWise:
     ```bash
     python manage.py projectimporter --sync-projects-to-pw
     ```
   - Sync a specific project by its PW ID:
     ```bash
     python manage.py projectimporter --sync-project-to-pw pw_id
     ```
   - Projects are automatically synced to ProjectWise when:
     - A PATCH request is made to the projects endpoint
     - Project data is updated through the API
   - Only projects with a valid `hkrId` will be synchronized
   - The sync follows overwrite rules to protect certain fields and avoid overwriting existing data

Scripts were used when dev and prod environments were setup for the first time.

More documentation on [Confluence](https://helsinkisolutionoffice.atlassian.net/wiki/spaces/IO/pages/8131444804/Infraohjelmointi+API+-sovellus#Project-Wise--integraatio).

## Production release

1. Create a release PR from develop to main
2. Wait for the PR pipeline to run and check that all checks pass
3. Merge the PR
4. Trigger build-infraohjelmointi-api-stageprod
5. Approve pipeline run in [Azure DevOps](https://dev.azure.com/City-of-Helsinki/infraohjelmointi/_build/). Deploy pipelines are triggered by the build pipeline but prod deploy needs to be approved separately (=2 approvals in total). To approve:
   1. Open the pipeline run you want to approve (from left menu, select Pipelines)
   2. Select the correct pipeline
   3. Select the run you need to approve
   4. Wait and click a button to approve it (pipeline run is paused until you approve).

<hr>

- Steps on Confluence with pictures: [Confluence](https://helsinkisolutionoffice.atlassian.net/wiki/spaces/IO/pages/8131444804/Infraohjelmointi+API+-sovellus#Tuotantoonvienti)
- Link to Azure DevOps services: [Azure DevOps](https://dev.azure.com/City-of-Helsinki/infraohjelmointi/_build/)
